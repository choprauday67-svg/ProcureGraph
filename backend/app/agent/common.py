"""Helpers shared by graph nodes."""
from __future__ import annotations

from typing import Optional

from app.agent.guardrails import UNTRUSTED_SYSTEM_RULES, wrap_untrusted  # noqa: F401  (re-exported for nodes)
from app.db.models import RFQ
from app.db.session import session_scope
from app.services import alert_service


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


def spec_summary(spec: dict) -> str:
    lines = [
        f"Item: {spec.get('item')}",
        f"Quantity: {spec.get('quantity')} {spec.get('unit') or 'units'}",
    ]
    for s in spec.get("specs") or []:
        lines.append(f"  - {s.get('name')}: {s.get('value')}")
    if spec.get("preferred_brands"):
        lines.append(f"Preferred brands: {', '.join(spec['preferred_brands'])}")
    if spec.get("delivery_location"):
        lines.append(f"Delivery location: {spec['delivery_location']}")
    if spec.get("deadline_days"):
        lines.append(f"Required delivery within: {spec['deadline_days']} days")
    if spec.get("target_budget_per_unit"):
        lines.append(f"Target budget: {spec.get('currency', '')} {spec['target_budget_per_unit']:,.0f} per unit")
    for r in spec.get("additional_requirements") or []:
        lines.append(f"Additional: {r}")
    return "\n".join(lines)
