"""parse_requirements: natural-language request -> validated RFQSpec."""
from __future__ import annotations

import logging
from datetime import date

from app.agent.common import set_status
from app.agent.llm import structured
from app.agent.state import ProcurementState, RFQSpec
from app.services import alert_service

log = logging.getLogger(__name__)

SYSTEM = """You are a senior procurement analyst. Convert the buyer's bulk purchase request into a
structured RFQ specification.

Rules:
- quantity is an integer count of units.
- target_budget_per_unit is the per-unit budget as a plain number. If the buyer gives a total budget,
  divide by quantity. Recognise ₹ / Rs / INR -> INR, $ -> USD, € -> EUR, £ -> GBP. "55k" = 55000,
  "1.2 lakh" = 120000, "2 crore" = 20000000.
- The budget is confidential. Put it ONLY in target_budget_per_unit, never in item, specs or additional_requirements.
- deadline_days: convert phrases like "within 3 weeks" to days (21). If a date is given, compute days from today.
- specs: every concrete technical requirement as name/value pairs.
- category: a short supplier-search category (e.g. "laptops / IT hardware", "office chairs / furniture").
- clarifications_needed: ONLY when item, quantity or delivery location is missing or genuinely ambiguous.
  Do not ask about optional details. Leave empty otherwise.
"""


async def parse_requirements(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    await set_status(rfq_id, "INTAKE")
    user = f"Today's date: {date.today().isoformat()}\n\nBuyer request:\n{state['raw_prompt']}"
    spec = await structured(RFQSpec, SYSTEM, user)
    spec_dict = spec.model_dump()

    if spec.clarifications_needed:
        await set_status(rfq_id, "NEEDS_CLARIFICATION", spec=spec_dict)
        await alert_service.emit(
            "Request needs clarification before vendor discovery",
            rfq_id=rfq_id,
            level="warning",
            kind="clarification_needed",
            payload={"questions": spec.clarifications_needed},
        )
        return {"rfq_spec": spec_dict, "status": "NEEDS_CLARIFICATION"}

    await set_status(rfq_id, "DISCOVERING", spec=spec_dict)
    await alert_service.audit("spec_parsed", rfq_id=rfq_id, data=spec_dict)
    return {"rfq_spec": spec_dict, "status": "DISCOVERING"}


def route_after_intake(state: ProcurementState) -> str:
    return "end" if state.get("status") == "NEEDS_CLARIFICATION" else "discover_vendors"
