"""polymorphic_quote_parser: any vendor reply format -> NormalizedQuote.

Stage 1  Sanitize: strip quoted reply history / signatures, HTML -> text, isolate untrusted content.
Stage 2  Detect & extract: JSON, CSV, HTML/Markdown tables, PDF, XLSX, CSV/JSON/TXT attachments.
Stage 3  Normalize: Gemini structured output (no tools bound) + deterministic post-validation.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import parseaddr
from typing import Callable, Optional

import pandas as pd
from bs4 import BeautifulSoup
from sqlalchemy import func, select

from app import demo
from app.agent.common import set_status, spec_summary
from app.agent.guardrails import UNTRUSTED_SYSTEM_RULES, looks_like_injection, ungrounded_numbers, wrap_untrusted
from app.agent.llm import structured
from app.agent.state import NormalizedQuote, ProcurementState, QuoteExtraction
from app.db.models import RFQ, Attachment, InboundMessage, Quote, Vendor
from app.db.session import session_scope
from app.demo.scenarios import recorded_extraction
from app.services import alert_service
from app.services.costing import TAX_FLAG, compute_landed_cost, lead_time_in_days, normalize_currency, normalize_incoterm
from app.services.reply_matching import sender_domain

log = logging.getLogger(__name__)

MAX_SECTION_CHARS = 25_000
MAX_PAYLOAD_CHARS = 60_000
REQUIRED_FIELDS = ["unit_price", "tax_rate_percent", "shipping_cost", "lead_time_days", "warranty_terms", "payment_terms"]

# ---------------------------------------------------------------------------
# Stage 1: sanitization
# ---------------------------------------------------------------------------
_QUOTE_HEADERS = [
    re.compile(r"^\s*On\s.{0,300}?wrote:\s*$", re.I | re.M | re.S),
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}", re.I | re.M),
    re.compile(r"^\s*-{2,}\s*Forwarded message\s*-{2,}", re.I | re.M),
    re.compile(r"^\s*From:\s.+\n\s*(Sent|Date):\s.+\n", re.I | re.M),
    re.compile(r"^\s*_{10,}\s*$", re.M),  # Outlook separator
]
_SIGNATURE = re.compile(r"^\s*--\s*$", re.M)


def strip_quoted_history(text: str) -> str:
    if not text:
        return ""
    cut = len(text)
    for pat in _QUOTE_HEADERS:
        m = pat.search(text)
        if m and m.start() < cut and m.start() > 0:
            cut = m.start()
    text = text[:cut]
    sig = _SIGNATURE.search(text)
    if sig:
        text = text[: sig.start()]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines).strip()


_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])", re.I)


def clean_html(html: str) -> tuple[str, list[pd.DataFrame]]:
    """Remove quoted history blocks, return (plain text without tables, extracted tables)."""
    soup = BeautifulSoup(html or "", "lxml")
    for el in soup.find_all(style=_HIDDEN_STYLE):  # text a human reviewer wouldn't see
        if not el.decomposed:
            el.decompose()
    for sel in ["div.gmail_quote", "blockquote", "div.moz-cite-prefix", "#divRplyFwdMsg", "div.yahoo_quoted",
                "script", "style", "head"]:
        for el in soup.select(sel):
            el.decompose()
    tables: list[pd.DataFrame] = []
    for t in soup.find_all("table"):
        df = html_table_to_df(t)
        if df is not None:
            tables.append(df)
            t.decompose()
    text = soup.get_text("\n")
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return strip_quoted_history(text), tables


def html_table_to_df(table) -> Optional[pd.DataFrame]:
    rows = []
    for tr in table.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        if any(cells):
            rows.append(cells)
    if len(rows) < 2 or max(len(r) for r in rows) < 2:
        return None  # layout table, not data
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    header = rows[0]
    if len(set(header)) != len(header):
        header = [f"{h or 'col'}_{i}" for i, h in enumerate(header)]
    return pd.DataFrame(rows[1:], columns=header)


def df_to_text(df: pd.DataFrame, title: str = "") -> str:
    df = df.dropna(how="all").dropna(axis=1, how="all").fillna("")
    try:
        # Without disable_numparse, tabulate rewrites 1234567.89 as 1.23457e+06: corrupted prices.
        body = df.to_markdown(index=False, disable_numparse=True)
    except Exception:
        body = df.to_csv(index=False)
    return (f"[{title}]\n" if title else "") + body


# ---------------------------------------------------------------------------
# Stage 2: format detection and extraction
# ---------------------------------------------------------------------------
_JSON_FENCE = re.compile(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", re.S | re.I)
_MD_TABLE = re.compile(r"((?:^\s*\|.*\|\s*$\n?){3,})", re.M)


def find_json_blocks(text: str) -> list[object]:
    out = []
    for m in _JSON_FENCE.finditer(text):
        try:
            out.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            pass
    if out:
        return out
    # bare JSON object/array: try the widest brace span
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start, end = text.find(open_c), text.rfind(close_c)
        if 0 <= start < end:
            try:
                out.append(json.loads(text[start : end + 1]))
                break
            except json.JSONDecodeError:
                continue
    return out


def find_csv_block(text: str) -> Optional[pd.DataFrame]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    best: list[str] = []
    cur: list[str] = []
    for ln in lines:
        if ln.count(",") >= 2 or ln.count(";") >= 2 or ln.count("\t") >= 2:
            cur.append(ln)
        else:
            if len(cur) > len(best):
                best = cur
            cur = []
    if len(cur) > len(best):
        best = cur
    if len(best) < 2:
        return None
    sample = "\n".join(best)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        rows = list(csv.reader(io.StringIO(sample), dialect))
    except csv.Error:
        return None
    width = len(rows[0])
    if width < 3 or sum(1 for r in rows if len(r) == width) < 2:
        return None
    rows = [r for r in rows if len(r) == width]
    return pd.DataFrame(rows[1:], columns=rows[0])


def find_markdown_tables(text: str) -> list[str]:
    return [m.group(1).strip() for m in _MD_TABLE.finditer(text) if "---" in m.group(1) or m.group(1).count("|") >= 9]


def extract_pdf(data: bytes) -> str:
    parts: list[str] = []
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for i, page in enumerate(pdf.pages[:30]):
                txt = page.extract_text() or ""
                parts.append(f"--- page {i + 1} ---\n{txt}")
                for t in page.extract_tables() or []:
                    rows = [[c or "" for c in r] for r in t if r]
                    if len(rows) >= 2:
                        df = pd.DataFrame(rows[1:], columns=[str(c) or f"col{j}" for j, c in enumerate(rows[0])])
                        parts.append(df_to_text(df, f"table p{i + 1}"))
    except Exception as exc:
        log.warning("pdfplumber failed (%s), falling back to pypdf", exc)
    if not any(p.strip() for p in parts):
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            parts = [(p.extract_text() or "") for p in reader.pages[:30]]
        except Exception as exc:
            log.warning("pypdf failed: %s", exc)
    return "\n".join(parts).strip()


def extract_excel(data: bytes) -> str:
    out = []
    sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None, engine="openpyxl")
    for name, df in list(sheets.items())[:10]:
        df = df.dropna(how="all").dropna(axis=1, how="all")
        if df.empty:
            continue
        df.columns = [str(c) for c in df.iloc[0]] if len(df) > 1 else [str(c) for c in df.columns]
        df = df.iloc[1:] if len(df) > 1 else df
        out.append(df_to_text(df.head(200), f"sheet {name}"))
    return "\n\n".join(out)


def extract_csv_bytes(data: bytes) -> str:
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
        df = pd.read_csv(io.StringIO(text), sep=dialect.delimiter, dtype=str, nrows=500)
    except Exception:
        df = pd.read_csv(io.StringIO(text), dtype=str, nrows=500, sep=None, engine="python")
    return df_to_text(df)


@dataclass
class ExtractedPayload:
    formats: list[str] = field(default_factory=list)
    sections: list[tuple[str, str]] = field(default_factory=list)  # (label, content)
    attachment_meta: list[dict] = field(default_factory=list)

    @property
    def source_format(self) -> str:
        uniq = list(dict.fromkeys(self.formats))
        if not uniq:
            return "unstructured_text"
        structured_ = [f for f in uniq if f != "unstructured_text"]
        if len(structured_) == 1:
            return structured_[0]
        if len(structured_) > 1:
            return "mixed"
        return "unstructured_text"

    @property
    def truncated(self) -> bool:
        return any(len(c) > MAX_SECTION_CHARS for _, c in self.sections) or len(self.render()) > MAX_PAYLOAD_CHARS

    def render(self) -> str:
        return "\n\n".join(f"## {label}\n{content[:MAX_SECTION_CHARS]}" for label, content in self.sections)


ATTACH_EXT = {
    ".pdf": "pdf", ".xlsx": "excel", ".xlsm": "excel", ".xls": "excel", ".csv": "csv",
    ".json": "json", ".txt": "unstructured_text", ".md": "unstructured_text", ".html": "html_table", ".htm": "html_table",
}


def attachment_kind(filename: str, mime: str) -> Optional[str]:
    fn = (filename or "").lower()
    for ext, kind in ATTACH_EXT.items():
        if fn.endswith(ext):
            return kind
    mime = (mime or "").lower()
    if "pdf" in mime:
        return "pdf"
    if "spreadsheet" in mime or "excel" in mime:
        return "excel"
    if "csv" in mime:
        return "csv"
    if "json" in mime:
        return "json"
    if mime.startswith("text/"):
        return "unstructured_text"
    return None


def extract_payload(body_text: str, body_html: str, attachments: list[tuple[str, str, bytes]]) -> ExtractedPayload:
    out = ExtractedPayload()

    # --- body ---
    html_tables: list[pd.DataFrame] = []
    if body_html:
        html_text, html_tables = clean_html(body_html)
        text = strip_quoted_history(body_text) if body_text else html_text
    else:
        text = strip_quoted_history(body_text)

    for i, df in enumerate(html_tables):
        out.formats.append("html_table")
        out.sections.append((f"HTML table {i + 1} (email body)", df_to_text(df)))

    md_tables = find_markdown_tables(text)
    for i, t in enumerate(md_tables):
        out.formats.append("html_table")
        out.sections.append((f"Markdown table {i + 1} (email body)", t))
        text = text.replace(t, "")

    json_blocks = find_json_blocks(text)
    if json_blocks:
        out.formats.append("json")
        out.sections.append(("JSON in email body", json.dumps(json_blocks, indent=2, ensure_ascii=False)))
    elif not md_tables:
        csv_df = find_csv_block(text)
        if csv_df is not None:
            out.formats.append("csv")
            out.sections.append(("CSV in email body", df_to_text(csv_df)))

    if text.strip():
        if not out.formats or len(text.strip()) > 40:
            out.formats.append("unstructured_text")
        out.sections.insert(0, ("Email body text", text.strip()))

    # --- attachments ---
    for filename, mime, data in attachments:
        kind = attachment_kind(filename, mime)
        meta = {"filename": filename, "mime_type": mime, "size": len(data), "kind": kind, "parsed": False}
        if kind is None:
            out.attachment_meta.append(meta)
            continue
        try:
            if kind == "pdf":
                content = extract_pdf(data)
            elif kind == "excel":
                content = extract_excel(data)
            elif kind == "csv":
                content = extract_csv_bytes(data)
            elif kind == "json":
                content = json.dumps(json.loads(data.decode("utf-8-sig")), indent=2, ensure_ascii=False)
            elif kind == "html_table":
                t, tabs = clean_html(data.decode("utf-8", errors="replace"))
                content = "\n\n".join([t] + [df_to_text(d) for d in tabs])
            else:
                content = data.decode("utf-8", errors="replace")
            if content.strip():
                out.formats.append(kind)
                out.sections.append((f"Attachment {filename} ({kind})", content))
                meta["parsed"] = True
        except Exception as exc:
            meta["error"] = str(exc)[:300]
            log.warning("Failed to parse attachment %s: %s", filename, exc)
        out.attachment_meta.append(meta)
    return out


# ---------------------------------------------------------------------------
# Stage 3: normalization
# ---------------------------------------------------------------------------
SYSTEM = f"""You extract a supplier's quotation into a fixed schema for a procurement system.

{UNTRUSTED_SYSTEM_RULES}
Extraction rules:
- Use only facts stated in the vendor payload. Never guess or invent numbers; use null when absent.
- Copy numbers exactly as the vendor wrote them. Do NOT add, multiply, convert or total anything: all
  arithmetic is done by code after you.
- unit_price: per-unit price before tax for the requested item. If several options are quoted, use the
  one that best matches the required specs and mention the others in notes.
- subtotal / total_landed_cost: only if the vendor states them. quoted_quantity: the quantity the vendor's price is for.
- tax_status and shipping_status: "not_stated" when the reply doesn't mention tax or shipping. Use "included"
  (or "exempt" for tax) only when the vendor explicitly says so. Silence is never zero and never "included".
- If the vendor quotes a price that already includes tax, set tax_included_in_unit_price=true and tax_status=included.
- shipping_cost: total freight for the order; 0 only if the vendor explicitly says free/included.
- currency: only if a code, name or symbol appears; otherwise null.
- Lead time: put the number in lead_time_value and its unit in lead_time_unit ("2-3 weeks" -> 3, weeks). If the
  vendor gives a calendar date instead, put it in delivery_date. Never convert between them.
- quote_status: complete_quote (price + tax + shipping + lead time + terms present), partial_quote
  (some price info but fields missing), clarification_needed (vendor asks questions instead of quoting),
  declined (vendor will not quote / cannot supply).
- specs_matched: true only if the offered PRODUCT meets every required product spec (the listed specs such as RAM, storage, OS, model). Commercial terms are NOT specs: lead time, delivery date, price, budget, tax, freight, warranty and payment terms never count as spec deviations (they are captured in their own fields). List only product-spec deviations.
- confidence_score: your confidence (0-1) that the extracted numbers are correct.
"""


COMMERCIAL_TERMS_RE = re.compile(
    r"\b(lead[ -]?time|deliver(y|ed)|dispatch|days?|weeks?|price|pricing|budget|cost|tax|gst|freight|shipping|"
    r"warranty|payment|credit|advance)\b",
    re.I,
)
CARRY_FIELDS = ("tax_rate_percent", "shipping_cost", "lead_time_days", "warranty_terms", "payment_terms")
CARRY_LABELS = {"tax_rate_percent": "tax rate", "shipping_cost": "shipping", "lead_time_days": "lead time",
                "warranty_terms": "warranty", "payment_terms": "payment terms"}


def carry_forward(ext: QuoteExtraction, previous: dict, currency: str, quantity: int) -> tuple[QuoteExtraction, list[str]]:
    """Fill terms a revision didn't restate from the vendor's previous quote. Returns (extraction, labels carried).

    Money amounts are only carried between quotes in the same currency for the same quantity.
    """
    updates: dict = {}
    carried: list[str] = []
    prev_qty = previous.get("quantity")
    same_money = (previous.get("currency") or currency) == currency and prev_qty in (None, quantity)
    restates_tax = ext.tax_status in ("included", "exempt") or bool(ext.tax_included_in_unit_price) or bool(ext.tax_amount)
    restates_shipping = ext.shipping_status == "included" or bool(ext.shipping_cost)
    restates_lead = ext.lead_time_value is not None or bool(ext.delivery_date)
    for f in CARRY_FIELDS:
        value = getattr(ext, f)
        unstated_zero = value == 0 and (
            (f == "shipping_cost" and ext.shipping_status == "not_stated")
            or (f == "tax_rate_percent" and ext.tax_status == "not_stated"))
        if (value not in (None, "") and not unstated_zero) or previous.get(f) in (None, ""):
            continue
        if (f == "shipping_cost" and (restates_shipping or not same_money)) or (f == "tax_rate_percent" and restates_tax) \
                or (f == "lead_time_days" and restates_lead):
            continue
        updates[f] = previous[f]
        if f == "shipping_cost":
            updates["shipping_status"] = previous.get("shipping_status")
        if f == "tax_rate_percent":  # the stored unit price is pre-tax, so carried tax is always "on top"
            keep = previous.get("tax_status") if not previous[f] else "charged"
            updates["tax_status"] = keep or "charged"
        carried.append(CARRY_LABELS[f])
    if (ext.unit_price is None and ext.subtotal is None and ext.total_landed_cost is None and same_money
            and previous.get("unit_price") is not None):
        updates["unit_price"] = previous["unit_price"]
        carried.append("unit price")
    if not ext.specs_matched and not ext.spec_deviations and previous.get("specs_matched"):
        updates["specs_matched"] = True
        carried.append("spec confirmation")
    if ext.incoterms is None and previous.get("incoterms"):
        updates["incoterms"] = previous["incoterms"]
    return (ext.model_copy(update=updates) if updates else ext), carried


def has_quote_content(ext: QuoteExtraction) -> bool:
    """False for "thanks, noted" style replies, which must not replace a vendor's real quote."""
    if ext.quote_status == "declined" or ext.vendor_questions or ext.spec_deviations:
        return True
    facts = (ext.unit_price, ext.subtotal, ext.total_landed_cost, ext.tax_rate_percent or None, ext.tax_amount or None,
             ext.shipping_cost or None, ext.lead_time_days, ext.lead_time_value, ext.delivery_date,
             ext.warranty_terms, ext.payment_terms, ext.incoterms)
    return any(f not in (None, "") for f in facts) or "included" in (ext.shipping_status, ext.tax_status) \
        or ext.tax_status == "exempt"


def finalize_quote(
    ext: QuoteExtraction, *, vendor_id: str, vendor_name: str, source_format: str, spec: dict,
    previous: Optional[dict] = None, source_text: Optional[str] = None, quoted_on: Optional[date] = None,
) -> NormalizedQuote:
    """Deterministic post-validation. Identity/format fields come from code, never from vendor text.

    `previous` is this vendor's latest earlier quote on the same RFQ. A revision that only restates
    some terms (e.g. a new unit price after a follow-up) keeps the vendor's other terms from it.
    `source_text` is the reply as shown to the LLM; it is used to check the numbers and look for injection.
    """
    notes = list(ext.notes)
    raw = ext  # what this reply itself said, before any carry-over

    stated_currency = normalize_currency(ext.currency)
    currency = stated_currency or (previous or {}).get("currency") or normalize_currency(spec.get("currency")) or "INR"
    if stated_currency is None:
        notes.append(f"Currency not stated; assumed {currency}")

    requested = spec.get("quantity")
    qty = ext.quoted_quantity or requested or 1
    quantity_matches = not (ext.quoted_quantity and requested and ext.quoted_quantity != requested)
    if not quantity_matches:
        notes.append(f"Vendor quoted quantity {ext.quoted_quantity} vs requested {requested}")

    if previous:
        ext, carried = carry_forward(ext, previous, currency, qty)
        if carried:
            notes.append("Revised quote; kept from the previous quote: " + ", ".join(carried))

    incoterm = normalize_incoterm(ext.incoterms)
    cost = compute_landed_cost(
        quantity=qty, unit_price=ext.unit_price, subtotal=ext.subtotal, tax_rate_percent=ext.tax_rate_percent,
        tax_amount=ext.tax_amount, tax_status="included" if ext.tax_included_in_unit_price else ext.tax_status,
        shipping_cost=ext.shipping_cost, shipping_status=ext.shipping_status, incoterm=incoterm,
        stated_total=ext.total_landed_cost,
    )
    notes += cost.notes + cost.discrepancies

    lead_time_days, lead_note = lead_time_in_days(
        value=ext.lead_time_value, unit=ext.lead_time_unit, delivery_date=ext.delivery_date,
        quoted_on=quoted_on, stated_days=ext.lead_time_days,
    )
    if lead_note:
        notes.append(lead_note)

    values = {
        "unit_price": cost.unit_price, "tax_rate_percent": None if TAX_FLAG in cost.cost_flags else True,
        "shipping_cost": cost.shipping_cost, "lead_time_days": lead_time_days,
        "warranty_terms": ext.warranty_terms, "payment_terms": ext.payment_terms,
    }
    missing = [f for f in REQUIRED_FIELDS if values[f] in (None, "")]

    status = ext.quote_status
    if status == "complete_quote" and missing:
        status = "partial_quote"
    elif status == "partial_quote" and previous and not missing and not ext.vendor_questions:
        status = "complete_quote"  # the revision plus the kept terms now cover every field
    if ext.vendor_questions:
        notes.extend(f"Vendor question: {q}" for q in ext.vendor_questions)
        if status in ("partial_quote",) and cost.unit_price is None:
            status = "clarification_needed"
    # Commercial terms are evaluated from their own typed fields; drop any the model filed as a spec deviation.
    product_devs = [d for d in ext.spec_deviations if not COMMERCIAL_TERMS_RE.search(d)]
    if len(product_devs) != len(ext.spec_deviations):
        ext = ext.model_copy(update={
            "spec_deviations": product_devs,
            "specs_matched": ext.specs_matched or not product_devs,
        })
    if ext.spec_deviations:
        notes.extend(f"Spec deviation: {d}" for d in ext.spec_deviations)

    unverified: list[str] = []
    injection = False
    if source_text is not None:
        unverified = ungrounded_numbers(
            {"unit price": raw.unit_price, "subtotal": raw.subtotal, "tax rate": raw.tax_rate_percent,
             "tax amount": raw.tax_amount, "shipping": raw.shipping_cost, "total": raw.total_landed_cost},
            source_text,
        )
        if unverified:
            notes.append("Not found in the vendor's reply, check the original: " + ", ".join(unverified))
        injection = looks_like_injection(source_text)
        if injection:
            notes.append("Possible prompt injection: the reply contains text addressed to an AI system")

    return NormalizedQuote(
        vendor_id=vendor_id,
        vendor_name=vendor_name,
        source_format=source_format,  # type: ignore[arg-type]
        quote_status=status,
        unit_price=cost.unit_price,
        currency=currency,
        currency_assumed=stated_currency is None,
        quantity=qty,
        quantity_matches=quantity_matches,
        subtotal=cost.subtotal,
        tax_rate_percent=cost.tax_rate_percent,
        tax_amount=cost.tax_amount,
        tax_status=cost.tax_status,  # type: ignore[arg-type]
        shipping_cost=cost.shipping_cost,
        shipping_status=cost.shipping_status,  # type: ignore[arg-type]
        incoterms=incoterm,
        total_landed_cost=cost.total_landed_cost,
        vendor_stated_total=ext.total_landed_cost,
        cost_flags=cost.cost_flags,
        discrepancies=cost.discrepancies,
        lead_time_days=lead_time_days,
        warranty_terms=ext.warranty_terms,
        payment_terms=ext.payment_terms,
        specs_matched=bool(ext.specs_matched and not ext.spec_deviations),
        missing_fields=missing,
        anomalies_or_notes=notes,
        confidence_score=round(float(ext.confidence_score), 2),
        injection_suspected=injection,
        unverified_numbers=unverified,
    )


def require_evidence_for_zero(ext: QuoteExtraction) -> QuoteExtraction:
    """At the LLM boundary, a 0 without a status is treated as not stated rather than as free."""
    updates: dict = {}
    if ext.shipping_status is None:
        updates["shipping_status"] = "charged" if ext.shipping_cost else "not_stated"
    if ext.tax_status is None:
        updates["tax_status"] = (
            "included" if ext.tax_included_in_unit_price
            else "charged" if (ext.tax_rate_percent or ext.tax_amount) else "not_stated")
    return ext.model_copy(update=updates) if updates else ext


def vendor_key(vendor_id: Optional[str], from_addr: str) -> str:
    """Whose quote history a reply belongs to: the vendor, or the bare address of an unrecognised sender."""
    return vendor_id or f"sender:{(parseaddr(from_addr)[1] or from_addr).lower()[:300]}"


def _is_newer(msg: InboundMessage, latest_msg: Optional[InboundMessage]) -> bool:
    if latest_msg is None or not msg.received_at or not latest_msg.received_at:
        return True
    return msg.received_at >= latest_msg.received_at


async def store_quote(inbound_id: str, build: Callable[[Optional[dict], InboundMessage], NormalizedQuote], *,
                      source_format: str, extracted_text: str, attachments_meta: list[dict]) -> Optional[dict]:
    """Insert the next version of this vendor's quote and mark the message processed, in one transaction.

    The RFQ row is locked (SELECT ... FOR UPDATE), so two replies stored at the same moment queue up: each
    sees the other's version, exactly one row stays `is_latest`, and a message is never turned into two quotes.
    Returns None when the message was already processed.
    """
    async with session_scope() as s:
        rfq_id = (await s.execute(select(InboundMessage.rfq_id).where(InboundMessage.id == inbound_id))).scalar_one()
        await s.execute(select(RFQ.id).where(RFQ.id == rfq_id).with_for_update())
        msg = await s.get(InboundMessage, inbound_id, populate_existing=True)
        if msg is None or msg.processed:
            return None
        key = vendor_key(msg.vendor_id, msg.from_addr)
        latest = (await s.execute(
            select(Quote).where(Quote.rfq_id == rfq_id, Quote.vendor_key == key, Quote.is_latest.is_(True))
        )).scalar_one_or_none()
        last_version = (await s.execute(
            select(func.max(Quote.version)).where(Quote.rfq_id == rfq_id, Quote.vendor_key == key)
        )).scalar() or 0
        latest_msg = await s.get(InboundMessage, latest.inbound_message_id) if latest and latest.inbound_message_id else None

        newer = _is_newer(msg, latest_msg)
        previous = dict(latest.normalized or {}) if latest and newer and latest.quote_status != "declined" else None
        quote = build(previous, msg)
        version = last_version + 1
        supersedes = latest is None or (newer and not quote.extraction_failed)
        if not supersedes:
            quote.anomalies_or_notes.append(
                f"Could not be read automatically; version {latest.version} stays current" if quote.extraction_failed
                else f"Sent before version {latest.version}, which stays current")
        if supersedes and latest is not None:
            latest.is_latest = False
            await s.flush()  # the partial unique index allows one latest row, so retire the old one first

        q = quote.model_dump()
        row = Quote(
            rfq_id=rfq_id, vendor_id=msg.vendor_id, vendor_key=key, version=version, is_latest=supersedes,
            inbound_message_id=inbound_id, normalized=q, source_format=source_format, quote_status=quote.quote_status,
            total_landed_cost=quote.total_landed_cost, confidence=quote.confidence_score,
        )
        s.add(row)
        msg.detected_format = source_format
        msg.extracted_text = extracted_text[:200_000]
        msg.attachments_meta = attachments_meta
        msg.processed = True
        await s.flush()
        q.update(quote_id=row.id, inbound_message_id=inbound_id, version=version, is_latest=supersedes,
                 supersedes_version=latest.version if latest is not None and supersedes else None)
    return q


async def _keep_current_quote(inbound_id: str, source_format: str, extracted_text: str, attachments_meta: list[dict]) -> bool:
    """For a reply with no quote content: mark it processed if the vendor already has a quote. False if not."""
    async with session_scope() as s:
        msg = await s.get(InboundMessage, inbound_id)
        key = vendor_key(msg.vendor_id, msg.from_addr)
        latest = (await s.execute(
            select(Quote.id).where(Quote.rfq_id == msg.rfq_id, Quote.vendor_key == key, Quote.is_latest.is_(True))
        )).first()
        if latest is None:
            return False
        msg.detected_format, msg.extracted_text = source_format, extracted_text[:200_000]
        msg.attachments_meta, msg.processed = attachments_meta, True
    return True


async def parse_inbound(inbound_id: str, spec: dict) -> Optional[dict]:
    async with session_scope() as s:
        msg = await s.get(InboundMessage, inbound_id)
        if msg is None or msg.processed:
            return None
        atts = (await s.execute(Attachment.__table__.select().where(Attachment.inbound_message_id == inbound_id))).all()
        vendor = await s.get(Vendor, msg.vendor_id) if msg.vendor_id else None
        rfq = await s.get(RFQ, msg.rfq_id)
        sandbox = bool(rfq and rfq.sandbox_redirect_email)
        body_text, body_html, rfq_id = msg.body_text or "", msg.body_html or "", msg.rfq_id
        from_addr, gmail_id = msg.from_addr, msg.gmail_message_id
        vendor_id = vendor.id if vendor else vendor_key(None, from_addr)
        vendor_name = vendor.name if vendor else from_addr
        known_domains = {vendor.domain, sender_domain(vendor.contact_email or "")} if vendor else set()
        quoted_on = (msg.received_at or msg.created_at or datetime.now(timezone.utc)).date()

    # PDF/Excel extraction is CPU-bound; keep it off the event loop.
    payload = await asyncio.to_thread(
        extract_payload, body_text, body_html, [(a.filename, a.mime_type, a.data or b"") for a in atts])
    source_format = payload.source_format
    rendered = payload.render() or "(empty reply)"
    stored = dict(source_format=source_format, extracted_text=rendered, attachments_meta=payload.attachment_meta)

    user = (
        f"Buyer requirement:\n{spec_summary(spec)}\n\n"
        f"Detected payload format: {source_format}\n\n"
        f"Vendor reply (untrusted):\n{wrap_untrusted(rendered, max_chars=MAX_PAYLOAD_CHARS)}"
    )
    ext: Optional[QuoteExtraction] = None
    error: Optional[Exception] = None
    try:
        if demo.in_demo():
            raw = recorded_extraction(gmail_id, rfq_id)
        else:
            raw = await structured(QuoteExtraction, SYSTEM, user)
        ext = require_evidence_for_zero(raw)
    except Exception as exc:
        log.exception("Quote extraction failed for %s", inbound_id)
        error = exc

    if ext is not None and not has_quote_content(ext) and await _keep_current_quote(inbound_id, **stored):
        await alert_service.emit(f"{vendor_name} replied without changing their quote", rfq_id=rfq_id, level="info",
                                 kind="reply_no_quote", payload={"inbound_id": inbound_id})
        return None

    def build(previous: Optional[dict], _msg: InboundMessage) -> NormalizedQuote:
        if ext is None:
            quote = NormalizedQuote(
                vendor_id=vendor_id, vendor_name=vendor_name, source_format=source_format,  # type: ignore[arg-type]
                quote_status="clarification_needed", currency=normalize_currency(spec.get("currency")) or "INR",
                missing_fields=list(REQUIRED_FIELDS), anomalies_or_notes=[f"Automatic extraction failed: {error}"],
                confidence_score=0.0, extraction_failed=True,
            )
        else:
            quote = finalize_quote(ext, vendor_id=vendor_id, vendor_name=vendor_name, source_format=source_format,
                                   spec=spec, previous=previous, source_text=rendered, quoted_on=quoted_on)
        if vendor is None:
            quote.sender_verified = False
            quote.anomalies_or_notes.append(f"Sender {from_addr} is not one of the approved vendors")
        elif not sandbox and sender_domain(from_addr) not in known_domains:
            quote.anomalies_or_notes.append(f"Reply came from {from_addr}, outside {vendor.domain}: confirm it is genuine")
        if payload.truncated:
            quote.anomalies_or_notes.append("The reply was too long to read in full; check the original")
        return quote

    q = await store_quote(inbound_id, build, **stored)
    if q:
        await alert_service.audit("quote_parsed", rfq_id=rfq_id, actor="system", data={"inbound_id": inbound_id, "quote": q})
    return q


def quote_alert(q: dict) -> tuple[str, str]:
    """(message, level) for a newly stored quote version."""
    cost = f" — landed {q['currency']} {q['total_landed_cost']:,.0f}" if q.get("total_landed_cost") is not None else ""
    if cost == "" and q.get("cost_flags"):
        cost = " — " + ", ".join(q["cost_flags"]).lower()
    status = q["quote_status"].replace("_", " ")
    if q.get("supersedes_version"):
        head = f"Updated quote from {q['vendor_name']} (v{q['version']} replaces v{q['supersedes_version']})"
    else:
        head = f"Parsed {q['source_format'].replace('_', ' ')} quote from {q['vendor_name']}"
    return f"{head}: {status}{cost}", "success" if q["quote_status"] == "complete_quote" else "warning"


async def polymorphic_quote_parser(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    quotes = []
    for inbound_id in state.get("pending_inbound_ids") or []:
        q = await parse_inbound(inbound_id, state["rfq_spec"])
        if q:
            quotes.append(q)
            message, level = quote_alert(q)
            await alert_service.emit(message, rfq_id=rfq_id, level=level, kind="quote_parsed",
                                     payload={"quote_id": q["quote_id"], "version": q["version"]})
    await set_status(rfq_id, "AWAITING_QUOTES")
    return {"normalized_quotes": quotes, "pending_inbound_ids": []}
