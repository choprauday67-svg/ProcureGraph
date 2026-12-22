"""Helpers shared by graph nodes."""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from typing import Optional

from app.agent.guardrails import UNTRUSTED_SYSTEM_RULES, wrap_untrusted  # noqa: F401  (re-exported for nodes)
from app.db.models import RFQ
from app.db.session import session_scope
from app.services import alert_service


def new_rfq_id() -> str:
    return f"PG-{datetime.now(timezone.utc).year}-{secrets.token_hex(2).upper()}"


async def set_status(rfq_id: str, status: str, *, error: Optional[str] = None, spec: Optional[dict] = None) -> None:
    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        if rfq is None:
            return
        rfq.status = status
        if error is not None:
            rfq.error = error
        if spec is not None:
            rfq.rfq_spec = spec
    alert_service.notify_rfq_changed(rfq_id, status)


_MONEY = r"(?:₹|\$|€|£|\b(?:rs|inr|usd|eur|gbp)\b\.?)"
_BUDGET_WORDS = re.compile(
    r"\bbudget|\b(?:target|max(?:imum)?|ceiling|cap) (?:unit )?(?:price|cost|spend)|\b(?:price|cost|spend(?:ing)?) (?:cap|ceiling|limit|target)"
    rf"|\b(?:under|below|within|up to|max(?:imum)?|at most|(?:not|no) (?:more than|exceed(?:ing)?))\b[^.\d]{{0,20}}{_MONEY}\s*\d", re.I)
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakhs?|lacs?|crores?|cr|million|m)?\b", re.I)
_SCALE = {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lac": 1e5, "crore": 1e7, "cr": 1e7, "million": 1e6, "m": 1e6}


def reveals_budget(text: str, spec: dict) -> bool:
    """True if text talks about a price limit, or contains the buyer's per-unit or total budget as a figure."""
    if _BUDGET_WORDS.search(text):
        return True
    budget = spec.get("target_budget_per_unit")
    if not budget or budget < 1000:  # small figures are too often a spec, such as 512 GB
        return False
    secret = (budget, budget * (spec.get("quantity") or 1))
    for number, unit in _AMOUNT.findall(text):
        value = float(number.replace(",", "")) * _SCALE.get(unit.lower().rstrip("s"), 1)
        if any(abs(value - s) < 0.5 for s in secret):
            return True
    return False


def spec_summary(spec: dict) -> str:
    """The requirement as vendors may see it. It never includes the buyer's budget: this text goes into emails and
    into prompts whose output reaches vendors. Budget checks read `target_budget_per_unit` from the spec itself."""
    lines = [
        f"Item: {spec.get('item')}",
        f"Quantity: {spec.get('quantity')} {spec.get('unit') or 'units'}",
    ]
    for s in spec.get("specs") or []:
        line = f"{s.get('name')}: {s.get('value')}"
        if not _BUDGET_WORDS.search(line):
            lines.append(f"  - {line}")
    if spec.get("preferred_brands"):
        lines.append(f"Preferred brands: {', '.join(spec['preferred_brands'])}")
    if spec.get("delivery_location"):
        lines.append(f"Delivery location: {spec['delivery_location']}")
    if spec.get("deadline_days"):
        lines.append(f"Required delivery within: {spec['deadline_days']} days")
    for r in spec.get("additional_requirements") or []:
        if not reveals_budget(r, spec):
            lines.append(f"Additional: {r}")
    return "\n".join(lines)
