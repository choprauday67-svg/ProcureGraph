"""polymorphic_quote_parser: any vendor reply format -> NormalizedQuote.

Stage 1  Sanitize: strip quoted reply history / signatures, HTML -> text, isolate untrusted content.
Stage 2  Detect & extract: JSON, CSV, HTML/Markdown tables, PDF, XLSX, CSV/JSON/TXT attachments.
Stage 3  Normalize: Gemini structured output (no tools bound) + deterministic post-validation.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd
from bs4 import BeautifulSoup
from sqlalchemy import select

from app.agent.common import UNTRUSTED_SYSTEM_RULES, set_status, spec_summary, wrap_untrusted
from app.agent.llm import structured
from app.agent.state import NormalizedQuote, ProcurementState, QuoteExtraction
from app.db.models import Attachment, InboundMessage, Quote, Vendor
from app.db.session import session_scope
from app.services import alert_service

log = logging.getLogger(__name__)

MAX_SECTION_CHARS = 25_000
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


def clean_html(html: str) -> tuple[str, list[pd.DataFrame]]:
    """Remove quoted history blocks, return (plain text without tables, extracted tables)."""
    soup = BeautifulSoup(html or "", "lxml")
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
        body = df.to_markdown(index=False)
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
- unit_price: per-unit price before tax for the requested item. If several options are quoted, use the
  one that best matches the required specs and mention the others in notes.
- If the vendor quotes a price that already includes tax, set tax_included_in_unit_price=true.
- shipping_cost: total freight for the order; 0 only if the vendor explicitly says free/included.
- lead_time_days: convert weeks to days (x7).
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


def finalize_quote(
    ext: QuoteExtraction, *, vendor_id: str, vendor_name: str, source_format: str, spec: dict,
    previous: Optional[dict] = None,
) -> NormalizedQuote:
    """Deterministic post-validation. Identity/format fields come from code, never from vendor text.

    `previous` is this vendor's latest earlier quote on the same RFQ. A revision that only restates
    some terms (e.g. a new unit price after a follow-up) keeps the vendor's other terms from it.
    """
    notes = list(ext.notes)
    if previous:
        carried = []
        updates: dict = {}
        for f in CARRY_FIELDS:
            if getattr(ext, f) in (None, "") and previous.get(f) not in (None, ""):
                updates[f] = previous[f]
                carried.append(CARRY_LABELS[f])
        if ext.unit_price is None and previous.get("unit_price") is not None:
            updates["unit_price"] = previous["unit_price"]
            carried.append("unit price")
        if not ext.specs_matched and not ext.spec_deviations and previous.get("specs_matched"):
            updates["specs_matched"] = True
            carried.append("spec confirmation")
        if updates:
            ext = ext.model_copy(update=updates)
            notes.append("Revised quote; kept from the previous quote: " + ", ".join(carried))
    qty = ext.quoted_quantity or spec.get("quantity") or 1
    if ext.quoted_quantity and spec.get("quantity") and ext.quoted_quantity != spec["quantity"]:
        notes.append(f"Vendor quoted quantity {ext.quoted_quantity} vs requested {spec['quantity']}")

    unit_price = ext.unit_price
    tax = ext.tax_rate_percent
    if ext.tax_included_in_unit_price and unit_price is not None and tax:
        unit_price = round(unit_price / (1 + tax / 100), 2)
        notes.append("Unit price was tax-inclusive; converted to pre-tax")
    elif ext.tax_included_in_unit_price and tax is None:
        tax = 0.0
        notes.append("Unit price stated as tax-inclusive (rate not given)")

    # Only compute a landed cost when every component is known; treating a missing tax rate or
    # freight charge as zero would understate the cost and could rank an incomplete quote first.
    computed = None
    if unit_price is not None and tax is not None and ext.shipping_cost is not None:
        computed = round(unit_price * qty * (1 + tax / 100) + ext.shipping_cost, 2)
    elif unit_price is not None:
        notes.append("Landed cost not computed: tax rate and/or shipping cost not stated")

    total = computed
    if ext.total_landed_cost is not None:
        if computed is not None and abs(ext.total_landed_cost - computed) > max(1.0, 0.02 * computed):
            notes.append(
                f"Vendor-stated total {ext.total_landed_cost:,.2f} differs from computed {computed:,.2f} "
                "(unit x qty x (1+tax) + shipping)"
            )
        if computed is None and unit_price is None:
            total = ext.total_landed_cost
        elif computed is None:
            total = ext.total_landed_cost
            notes.append("Using vendor-stated total; could not verify it from components")

    missing = []
    values = {
        "unit_price": unit_price, "tax_rate_percent": tax, "shipping_cost": ext.shipping_cost,
        "lead_time_days": ext.lead_time_days, "warranty_terms": ext.warranty_terms, "payment_terms": ext.payment_terms,
    }
    for f in REQUIRED_FIELDS:
        if values[f] in (None, ""):
            missing.append(f)

    status = ext.quote_status
    if status == "complete_quote" and missing:
        status = "partial_quote"
    elif status == "partial_quote" and previous and not missing and not ext.vendor_questions:
        status = "complete_quote"  # the revision plus the kept terms now cover every field
    if ext.vendor_questions:
        notes.extend(f"Vendor question: {q}" for q in ext.vendor_questions)
        if status in ("partial_quote",) and unit_price is None:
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

    return NormalizedQuote(
        vendor_id=vendor_id,
        vendor_name=vendor_name,
        source_format=source_format,  # type: ignore[arg-type]
        quote_status=status,
        unit_price=unit_price,
        currency=(ext.currency or spec.get("currency") or "INR").upper()[:3],
        tax_rate_percent=tax,
        shipping_cost=ext.shipping_cost,
        total_landed_cost=total,
        lead_time_days=ext.lead_time_days,
        warranty_terms=ext.warranty_terms,
        payment_terms=ext.payment_terms,
        specs_matched=bool(ext.specs_matched and not ext.spec_deviations),
        missing_fields=missing,
        anomalies_or_notes=notes,
        confidence_score=round(float(ext.confidence_score), 2),
    )


async def parse_inbound(inbound_id: str, spec: dict) -> Optional[dict]:
    async with session_scope() as s:
        msg = await s.get(InboundMessage, inbound_id)
        if msg is None or msg.processed:
            return None
        atts = (await s.execute(Attachment.__table__.select().where(Attachment.inbound_message_id == inbound_id))).all()
        vendor = await s.get(Vendor, msg.vendor_id) if msg.vendor_id else None
        body_text, body_html, rfq_id = msg.body_text or "", msg.body_html or "", msg.rfq_id
        vendor_id = vendor.id if vendor else (msg.vendor_id or "unknown")
        vendor_name = vendor.name if vendor else msg.from_addr
        previous = None
        if msg.vendor_id:
            prev_row = (await s.execute(
                select(Quote).where(Quote.rfq_id == rfq_id, Quote.vendor_id == msg.vendor_id)
                .order_by(Quote.created_at.desc()).limit(1)
            )).scalars().first()
            if prev_row is not None and prev_row.quote_status not in ("declined",):
                previous = dict(prev_row.normalized or {})

    payload = extract_payload(body_text, body_html, [(a.filename, a.mime_type, a.data or b"") for a in atts])
    source_format = payload.source_format
    rendered = payload.render() or "(empty reply)"

    user = (
        f"Buyer requirement:\n{spec_summary(spec)}\n\n"
        f"Detected payload format: {source_format}\n\n"
        f"Vendor reply (untrusted):\n{wrap_untrusted(rendered)}"
    )
    try:
        ext = await structured(QuoteExtraction, SYSTEM, user)
        quote = finalize_quote(ext, vendor_id=vendor_id, vendor_name=vendor_name, source_format=source_format,
                               spec=spec, previous=previous)
    except Exception as exc:
        log.exception("Quote extraction failed for %s", inbound_id)
        quote = NormalizedQuote(
            vendor_id=vendor_id, vendor_name=vendor_name, source_format=source_format,  # type: ignore[arg-type]
            quote_status="clarification_needed", currency=spec.get("currency") or "INR",
            missing_fields=list(REQUIRED_FIELDS), anomalies_or_notes=[f"Automatic extraction failed: {exc}"],
            confidence_score=0.0,
        )

    q = quote.model_dump()
    async with session_scope() as s:
        msg = await s.get(InboundMessage, inbound_id)
        msg.detected_format = source_format
        msg.extracted_text = rendered[:200_000]
        msg.attachments_meta = payload.attachment_meta
        msg.processed = True
        row = Quote(
            rfq_id=rfq_id, vendor_id=msg.vendor_id, inbound_message_id=inbound_id, normalized=q,
            source_format=source_format, quote_status=quote.quote_status,
            total_landed_cost=quote.total_landed_cost, confidence=quote.confidence_score,
        )
        s.add(row)
        await s.flush()
        q["quote_id"] = row.id
        q["inbound_message_id"] = inbound_id
    await alert_service.audit("quote_parsed", rfq_id=rfq_id, actor="system", data={"inbound_id": inbound_id, "quote": q})
    return q


async def polymorphic_quote_parser(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    quotes = []
    for inbound_id in state.get("pending_inbound_ids") or []:
        q = await parse_inbound(inbound_id, state["rfq_spec"])
        if q:
            quotes.append(q)
            level = "success" if q["quote_status"] == "complete_quote" else "warning"
            cost = f" — landed {q['currency']} {q['total_landed_cost']:,.0f}" if q.get("total_landed_cost") else ""
            await alert_service.emit(
                f"Parsed {q['source_format'].replace('_', ' ')} quote from {q['vendor_name']}: "
                f"{q['quote_status'].replace('_', ' ')}{cost}",
                rfq_id=rfq_id, level=level, kind="quote_parsed", payload={"quote_id": q["quote_id"]},
            )
    await set_status(rfq_id, "AWAITING_QUOTES")
    return {"normalized_quotes": quotes, "pending_inbound_ids": []}
