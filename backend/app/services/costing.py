"""Deterministic quote maths: landed cost, currency conversion, delivery dates and ranking.

The LLM only copies facts out of a vendor's reply. Every sum, comparison, date difference and ranking
in ProcureGraph happens here, in plain Python over typed values. Nothing in this module does I/O.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Optional

CENT = Decimal("0.01")

# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def to_number(value: Any) -> Optional[float]:
    """Parse '₹52,000.00', 'Rs. 5,20,000' or '1.234,56' to a float. None when it isn't one finite number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        f = float(value)
        return f if math.isfinite(f) else None
    s = re.sub(r"[\s\u00a0\u202f']", "", str(value))
    m = re.search(r"-?\d[\d.,]*", s)
    if not m or re.search(r"\d", s[m.end():]):  # e.g. "10-12" or "5x3": not a single number
        return None
    n = m.group(0).rstrip(".,")
    if "," in n and "." in n:
        decimal_sep = "," if n.rfind(",") > n.rfind(".") else "."
        n = n.replace("." if decimal_sep == "," else ",", "").replace(",", ".")
    elif "," in n:
        # 1,234 / 1,23,456 are thousands separators (including Indian grouping); 12,5 is a decimal comma
        n = n.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{2,3})*,\d{3}", n) else n.replace(",", ".")
    try:
        return float(n)
    except ValueError:
        return None


def _dec(value: Optional[float]) -> Optional[Decimal]:
    try:
        return None if value is None else Decimal(str(value))
    except InvalidOperation:
        return None


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _close(a: Decimal, b: Decimal, pct: str = "0.005") -> bool:
    """Equal within 1 currency unit or 0.5%, whichever is larger (vendors round)."""
    return abs(a - b) <= max(Decimal(1), abs(b) * Decimal(pct))


# ---------------------------------------------------------------------------
# Currency
# ---------------------------------------------------------------------------
_CURRENCY_ALIASES = {
    "₹": "INR", "RS": "INR", "RS.": "INR", "INR.": "INR", "RUPEE": "INR", "RUPEES": "INR",
    "$": "USD", "US$": "USD", "DOLLAR": "USD", "DOLLARS": "USD", "USDOLLARS": "USD",
    "€": "EUR", "EURO": "EUR", "EUROS": "EUR", "£": "GBP", "POUND": "GBP", "POUNDS": "GBP",
    "RMB": "CNY", "¥": "JPY",
}


def normalize_currency(raw: Optional[str]) -> Optional[str]:
    """ISO code, or None when the text isn't a currency we recognise."""
    key = re.sub(r"\s", "", (raw or "")).upper()
    if key in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[key]
    return key if re.fullmatch(r"[A-Z]{3}", key) else None


@dataclass(frozen=True)
class FxTable:
    """Buyer-configured rates: 1 unit of a currency = `rates[currency]` units of `reference`."""

    reference: str = "INR"
    rates: dict[str, float] = field(default_factory=dict)

    @classmethod
    def parse(cls, reference: str, raw: str) -> "FxTable":
        """`raw` looks like 'USD=83.2,EUR=90.5'. A malformed entry fails loudly: a wrong rate misranks quotes."""
        ref = normalize_currency(reference)
        if ref is None:
            raise ValueError(f"FX_REFERENCE_CURRENCY {reference!r} is not a currency code")
        rates: dict[str, float] = {}
        for part in filter(None, (p.strip() for p in (raw or "").split(","))):
            code, _, value = part.partition("=")
            cur, rate = normalize_currency(code), to_number(value)
            if cur is None or not rate or rate <= 0:
                raise ValueError(f"FX_RATES entry {part!r} is invalid; expected e.g. USD=83.2")
            rates[cur] = rate
        return cls(ref, rates)

    def rate(self, source: str, target: str) -> Optional[float]:
        """Multiplier from source to target, or None when it isn't configured."""
        if source == target:
            return 1.0
        table = {**self.rates, self.reference: 1.0}
        if source not in table or target not in table:
            return None
        return float(_dec(table[source]) / _dec(table[target]))


# ---------------------------------------------------------------------------
# Landed cost
# ---------------------------------------------------------------------------
INCOTERMS = ("EXW", "FCA", "FAS", "FOB", "CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP")
SELLER_PAYS_FREIGHT = {"CPT", "CIP", "DAP", "DPU", "DDP"}
BUYER_PAYS_FREIGHT = {"EXW", "FCA", "FAS", "FOB"}

SHIPPING_FLAG = "Shipping not specified"
TAX_FLAG = "Tax not specified"


def normalize_incoterm(raw: Optional[str]) -> Optional[str]:
    m = re.search(rf"\b({'|'.join(INCOTERMS)})\b", (raw or "").upper())
    return m.group(1) if m else None


@dataclass
class CostBreakdown:
    quantity: int
    unit_price: Optional[float] = None  # before tax
    subtotal: Optional[float] = None  # goods, before tax
    tax_rate_percent: Optional[float] = None
    tax_amount: Optional[float] = None
    tax_status: str = "not_stated"
    shipping_cost: Optional[float] = None
    shipping_status: str = "not_stated"
    total_landed_cost: Optional[float] = None
    cost_flags: list[str] = field(default_factory=list)  # what stops us computing a landed cost
    discrepancies: list[str] = field(default_factory=list)  # numbers that contradict each other
    notes: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.total_landed_cost is not None


def compute_landed_cost(
    *,
    quantity: int,
    unit_price: Optional[float] = None,
    subtotal: Optional[float] = None,
    tax_rate_percent: Optional[float] = None,
    tax_amount: Optional[float] = None,
    tax_status: Optional[str] = None,
    shipping_cost: Optional[float] = None,
    shipping_status: Optional[str] = None,
    incoterm: Optional[str] = None,
    stated_total: Optional[float] = None,
) -> CostBreakdown:
    """goods + tax + shipping, only when each part was actually stated.

    An explicit zero ("free delivery", "GST exempt", "all inclusive") counts as stated. An absent value
    never becomes zero: the total stays None and `cost_flags` says why.
    """
    out = CostBreakdown(quantity=quantity)

    def clean(label: str, value: Optional[float]) -> Optional[Decimal]:
        d = _dec(to_number(value))
        if d is not None and d < 0:
            out.discrepancies.append(f"{label} was negative ({d}) and was ignored")
            return None
        return d

    unit, stated_sub = clean("Unit price", unit_price), clean("Subtotal", subtotal)
    rate, amount = clean("Tax rate", tax_rate_percent), clean("Tax amount", tax_amount)
    ship, total_said = clean("Shipping", shipping_cost), clean("Total", stated_total)
    if rate is not None and rate > 100:
        out.discrepancies.append(f"Tax rate {rate}% is not plausible and was ignored")
        rate = None
    elif rate is not None and 0 < rate < 1:
        out.discrepancies.append(f"Tax rate {rate}% looks like a fraction rather than a percentage")

    # --- shipping: charged | included | not_stated ---
    if shipping_status == "not_stated" and not ship:
        ship = None  # a 0 with no evidence behind it is "not stated", not "free"
    elif shipping_status == "included":
        if ship:
            out.notes.append(f"Shipping {ship:,.2f} is stated as included in the price, so it isn't added again")
        ship = Decimal(0)
        if incoterm in BUYER_PAYS_FREIGHT:
            out.discrepancies.append(f"{incoterm} means the buyer pays freight, but shipping is stated as included")
    if ship is None and incoterm in SELLER_PAYS_FREIGHT:
        ship = Decimal(0)
        out.notes.append(f"Shipping included under {incoterm} terms")
    if ship is None:
        out.shipping_status = "not_stated"
        out.cost_flags.append(SHIPPING_FLAG)
        if incoterm in BUYER_PAYS_FREIGHT:
            out.notes.append(f"{incoterm} terms: freight is on top of this price")
    else:
        out.shipping_status = "charged" if ship else "included"

    # --- tax: charged | included | exempt | not_stated ---
    inclusive = tax_status == "included"
    if tax_status == "exempt":
        if rate or amount:
            out.discrepancies.append("Tax is stated as exempt but a tax charge is also given")
        else:
            rate = amount = Decimal(0)
    elif tax_status == "not_stated" and not rate and not amount:
        rate = amount = None
    tax_known = inclusive or rate is not None or amount is not None
    if not tax_known:
        out.cost_flags.append(TAX_FLAG)
    else:
        out.tax_status = "included" if inclusive else "charged" if (rate or amount) else "exempt"

    # --- goods ---
    if unit is None and stated_sub is not None and quantity:
        unit = stated_sub / quantity
        out.notes.append(f"Unit price derived from subtotal {stated_sub:,.2f} / {quantity}")
    goods: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    if unit is not None:
        gross = unit * quantity
        if stated_sub is not None and not _close(stated_sub, gross):
            out.discrepancies.append(
                f"Stated subtotal {stated_sub:,.2f} does not equal unit price x quantity "
                f"({unit:,.2f} x {quantity} = {gross:,.2f})"
            )
        goods = gross
        if inclusive:
            if rate:
                goods = gross / (1 + rate / 100)
                out.notes.append("Unit price was tax-inclusive; converted to pre-tax")
            elif amount:
                goods = gross - amount
                out.notes.append("Unit price was tax-inclusive; converted to pre-tax")
            else:
                rate = Decimal(0)
                out.notes.append("Unit price stated as tax-inclusive (rate not given)")
            tax = gross - goods
            unit = goods / quantity if quantity else unit
        elif rate is not None:
            tax = goods * rate / 100
            if amount is not None and not _close(amount, tax):
                if ship and _close(amount, (goods + ship) * rate / 100):
                    tax = amount
                    out.notes.append("Tax is also charged on shipping")
                else:
                    out.discrepancies.append(
                        f"Stated tax {amount:,.2f} does not equal {rate}% of {goods:,.2f} ({tax:,.2f})"
                    )
        elif amount is not None:
            tax = amount
        if rate is None and tax is not None and goods:
            rate = tax / goods * 100
            out.notes.append(f"Tax rate derived from the stated tax amount ({rate:.2f}%)")

    # --- total ---
    total: Optional[Decimal] = None
    if goods is not None and tax is not None and ship is not None:
        total = _money(goods + tax + ship)
        if total_said is not None and not _close(total_said, total):
            out.discrepancies.append(
                f"Vendor-stated total {total_said:,.2f} differs from computed {total:,.2f} (goods + tax + shipping)"
            )
    elif unit is None:
        out.cost_flags.insert(0, "Unit price not specified")
        if total_said is not None and tax_known and ship is not None:
            total = _money(total_said)
            out.cost_flags.remove("Unit price not specified")
            out.notes.append("Using the vendor-stated total; it could not be verified from its components")
    if total is None and out.cost_flags:
        out.notes.append("Landed cost not calculated: " + ", ".join(f.lower() for f in out.cost_flags))

    def num(d: Optional[Decimal]) -> Optional[float]:
        return None if d is None else float(_money(d))

    out.unit_price, out.subtotal, out.tax_amount = num(unit), num(goods), num(tax)
    out.tax_rate_percent, out.shipping_cost, out.total_landed_cost = num(rate), num(ship), num(total)
    return out


# ---------------------------------------------------------------------------
# Delivery dates
# ---------------------------------------------------------------------------
_UNIT_DAYS = {"days": 1, "weeks": 7, "months": 30}


def lead_time_in_days(
    *, value: Optional[float] = None, unit: Optional[str] = None, delivery_date: Optional[str] = None,
    quoted_on: Optional[date] = None, stated_days: Optional[int] = None,
) -> tuple[Optional[int], Optional[str]]:
    """(calendar days from the quote date, note). The LLM copies '3' + 'weeks' or a date; we do the maths."""
    if value is not None and value >= 0 and unit:
        if unit == "business_days":
            return math.ceil(value * 7 / 5), f"Lead time of {value:g} business days counted as calendar days"
        if unit in _UNIT_DAYS:
            return math.ceil(value * _UNIT_DAYS[unit]), None
    if delivery_date and quoted_on:
        try:
            days = (date.fromisoformat(delivery_date.strip()[:10]) - quoted_on).days
        except ValueError:
            return stated_days, f"Could not read the delivery date {delivery_date!r}"
        if days < 0:
            return None, f"Stated delivery date {delivery_date} is before the quote was sent"
        return days, f"Lead time counted from the stated delivery date {delivery_date}"
    return (stated_days if stated_days is None or stated_days >= 0 else None), None


def delivery_overrun_days(*, needed_by: date, quoted_on: date, lead_time_days: int) -> int:
    """Days past the need-by date if ordered on the day the quote arrived. <= 0 means on time."""
    return (quoted_on + timedelta(days=lead_time_days) - needed_by).days


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------
def _not_comparable(q: dict, rate: Optional[float], base: str) -> Optional[str]:
    if q.get("quote_status") == "declined":
        return "Vendor declined"
    if q.get("quote_status") == "clarification_needed":
        return "Vendor needs clarification first"
    if q.get("sender_verified") is False:
        return "Sender is not one of the approved vendors"
    if q.get("quantity_matches") is False:
        return f"Quoted for {q.get('quantity')} units, not the requested quantity"
    if q.get("total_landed_cost") is None:
        flags = q.get("cost_flags") or ["Landed cost unknown"]
        return ", ".join(flags)
    # Quotes stored before cost_flags existed may hold a total that leaves out tax or shipping.
    if "cost_flags" not in q and (q.get("tax_rate_percent") is None or q.get("shipping_cost") is None):
        return "Tax or shipping not specified"
    if rate is None:
        return f"Quoted in {q.get('currency')}; no exchange rate to {base} is configured"
    return None


def rank_quotes(quotes: list[dict], base_currency: Optional[str], fx: FxTable) -> list[dict]:
    """Annotate every quote with its base-currency total and rank; the order of `quotes` is kept.

    Only latest versions with a complete, comparable landed cost get a rank. `is_best` is the cheapest
    of those that meet the specs, or the cheapest overall when none does.
    """
    base = normalize_currency(base_currency) or fx.reference
    out, ranked = [], []
    for q in quotes:
        rate = fx.rate(q.get("currency") or base, base)
        reason = _not_comparable(q, rate, base)
        total = q.get("total_landed_cost")
        row = {
            **q,
            "base_currency": base,
            "fx_rate": rate,
            "total_in_base_currency": (
                float(_money(_dec(total) * _dec(rate))) if total is not None and rate is not None else None
            ),
            "not_comparable_reason": reason,
            "rank": None,
            "is_best": False,
        }
        out.append(row)
        if reason is None and q.get("is_latest", True):
            ranked.append(row)
    ranked.sort(key=lambda r: (r["total_in_base_currency"], str(r.get("quote_id") or "")))
    for i, r in enumerate(ranked, 1):
        r["rank"] = i
    best = next((r for r in ranked if r.get("specs_matched")), ranked[0] if ranked else None)
    if best:
        best["is_best"] = True
    return out
