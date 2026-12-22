"""Replies that arrive while the graph isn't waiting for any: during exception review, or after closing.

They are parsed and versioned so the comparison is always current, without touching the graph's
checkpoint: a pending human decision stays pending, and a closed request stays closed.
"""
from __future__ import annotations

from app.agent.nodes.evaluator import assess_quote, best_quote, best_summary
from app.agent.nodes.parser import parse_inbound, quote_alert
from app.db.models import RFQ
from app.db.session import session_scope
from app.services import alert_service


async def ingest_outside_graph(rfq_id: str, inbound_ids: list[str]) -> None:
    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        if rfq is None:
            return
        spec, closed = dict(rfq.rfq_spec or {}), rfq.status == "COMPLETED"

    for inbound_id in inbound_ids:
        q = await parse_inbound(inbound_id, spec)
        if not q:
            continue
        message, level = quote_alert(q)
        reasons, _ = assess_quote(q, spec) if q.get("sender_verified") else ([], "")
        if not q.get("sender_verified"):
            message += ". The sender isn't one of your approved vendors, so it isn't ranked."
            level = "critical"
        elif closed:
            message += ". It arrived after this request was closed." + best_summary(await best_quote(rfq_id))
            if reasons:
                message += " Check: " + "; ".join(reasons) + "."
            level = "warning"
        else:
            if reasons:
                message += ". Check: " + "; ".join(reasons)
                level = "warning"
            message += ". Finish the open review to act on it."
        await alert_service.emit(message, rfq_id=rfq_id, level=level, kind="quote_parsed",
                                 payload={"quote_id": q["quote_id"], "version": q["version"]})
    alert_service.notify_rfq_changed(rfq_id)
