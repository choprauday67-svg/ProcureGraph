"""evaluate_quotes + Human Checkpoint 2 (exception review) + follow-up dispatch.

All routing decisions here are made by code over typed NormalizedQuote fields. Vendor text can only
influence the *content* of a follow-up draft, which a human reviews before it is sent.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from langgraph.types import interrupt
from sqlalchemy import select

from app.agent.common import set_status, spec_summary
from app.agent.llm import text as llm_text
from app.agent.state import ProcurementState
from app.db.models import RFQ, FollowUp, InboundMessage, Quote, SentThread, Vendor
from app.db.session import session_scope
from app.services import alert_service, gmail_service

log = logging.getLogger(__name__)

FIELD_LABELS = {
    "unit_price": "unit price (excluding tax)",
    "tax_rate_percent": "applicable tax / GST rate",
    "shipping_cost": "shipping / freight cost to the delivery location",
    "lead_time_days": "lead time in days",
    "warranty_terms": "warranty terms",
    "payment_terms": "payment terms",
}


def assess_quote(q: dict, spec: dict) -> tuple[list[str], str]:
    """Return (reasons, severity). Empty reasons == quote is acceptable."""
    reasons: list[str] = []
    severity = "warning"
    status = q.get("quote_status")
    if status == "declined":
        return [], "warning"
    if status == "clarification_needed":
        reasons.append("Vendor needs clarification before quoting")
        severity = "critical"

    budget = spec.get("target_budget_per_unit")
    unit = q.get("unit_price")
    if budget and unit is not None:
        spec_cur = (spec.get("currency") or "").upper()
        q_cur = (q.get("currency") or "").upper()
        if spec_cur and q_cur and spec_cur != q_cur:
            reasons.append(f"Quoted in {q_cur}, budget is in {spec_cur}: verify conversion")
        elif unit > budget:
            pct = (unit - budget) / budget * 100
            reasons.append(f"Over budget: {q_cur} {unit:,.0f}/unit vs target {budget:,.0f} (+{pct:.1f}%)")
            if pct > 15:
                severity = "critical"

    deadline = spec.get("deadline_days")
    lead = q.get("lead_time_days")
    if deadline and lead is not None and lead > deadline:
        reasons.append(f"Lead time {lead} days exceeds required {deadline} days")
        severity = "critical"

    missing = q.get("missing_fields") or []
    if missing:
        reasons.append("Missing: " + ", ".join(FIELD_LABELS.get(f, f) for f in missing))

    if unit is not None and not q.get("specs_matched"):
        reasons.append("Offer does not confirm all required specifications")

    if (q.get("confidence_score") or 0) < 0.5 and status != "clarification_needed":
        reasons.append(f"Low extraction confidence ({q.get('confidence_score')}): verify manually")

    return reasons, severity


ANSWER_PLACEHOLDER = "[YOUR ANSWER - fill in before sending]"


def answers_block(questions: list[str]) -> str:
    """Vendor questions are answered by the human, never by the model: it can't know facts that
    aren't in the requirement, and a made-up answer would be a commitment made on the buyer's behalf."""
    lines = ["Answers to your questions:"]
    for i, q in enumerate(questions, 1):
        lines += [f"{i}. {q}", f"   {ANSWER_PLACEHOLDER}"]
    return "\n".join(lines)


async def draft_followup(spec: dict, q: dict, reasons: list[str], rfq_id: str) -> tuple[str, str]:
    subject = f"Re: [{rfq_id}] Request for Quotation: {spec.get('quantity')} x {spec.get('item')}"
    missing = [FIELD_LABELS.get(f, f) for f in (q.get("missing_fields") or [])]
    vendor_questions = [n.removeprefix("Vendor question: ") for n in q.get("anomalies_or_notes", []) if n.startswith("Vendor question:")]
    system = (
        "Write a concise, courteous follow-up email from a procurement team to a supplier about their quotation. "
        "Address ONLY the issues listed below; never raise an issue that is not in the list (for example, do not "
        "mention price or budget unless a budget issue is listed). For missing fields, ask for them explicitly. For budget gaps, ask for their best "
        "price for the full volume without revealing the exact budget. For lead-time gaps, ask whether expedited "
        "delivery is possible. Do NOT answer or mention the supplier's questions at all: a separate answers "
        "section written by the buyer is added after your text. Plain text, include a greeting, and end with "
        "exactly the line ANSWERS_GO_HERE followed by a sign-off as 'Procurement Team'. Do not invent facts."
    )
    user = (
        f"Supplier: {q.get('vendor_name')}\nRequirement:\n{spec_summary(spec)}\n\n"
        f"Issues to address:\n- " + "\n- ".join(reasons)
        + (f"\n\nFields to request: {', '.join(missing)}" if missing else "")
    )
    try:
        body = await llm_text(system, user, temperature=0.3)
        if vendor_questions:
            block = answers_block(vendor_questions)
            body = body.replace("ANSWERS_GO_HERE", block) if "ANSWERS_GO_HERE" in body else (
                body.rstrip() + "\n\n" + block)
        else:
            body = body.replace("ANSWERS_GO_HERE\n", "").replace("ANSWERS_GO_HERE", "")
    except Exception as exc:
        log.warning("Follow-up drafting failed, using template: %s", exc)
        body = (
            f"Dear {q.get('vendor_name')} team,\n\nThank you for your response to our RFQ {rfq_id}. "
            "Before we can evaluate it, could you please address the following:\n\n- "
            + "\n- ".join(reasons)
            + (("\n\n" + answers_block(vendor_questions)) if vendor_questions else "")
            + "\n\nBest regards,\nProcurement Team"
        )
    return subject, body


async def evaluate_quotes(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    spec = state["rfq_spec"]
    evaluated = set(state.get("evaluated_quote_ids") or [])
    new_quotes = [q for q in state.get("normalized_quotes") or [] if q.get("quote_id") not in evaluated]

    exceptions: list[dict] = list(state.get("exception_queue") or [])
    for q in new_quotes:
        evaluated.add(q["quote_id"])
        if q.get("quote_status") == "declined":
            await alert_service.emit(f"{q['vendor_name']} declined to quote", rfq_id=rfq_id, level="info", kind="quote_declined")
            continue
        reasons, severity = assess_quote(q, spec)
        if not reasons:
            continue
        subject, body = await draft_followup(spec, q, reasons, rfq_id)
        async with session_scope() as s:
            fu = FollowUp(
                rfq_id=rfq_id, vendor_id=q["vendor_id"], quote_id=q.get("quote_id"),
                reasons=reasons, draft_subject=subject, draft_body=body,
            )
            s.add(fu)
            await s.flush()
            fu_id = fu.id
        exceptions.append(
            {
                "exception_id": str(uuid.uuid4()),
                "vendor_id": q["vendor_id"],
                "vendor_name": q["vendor_name"],
                "quote_id": q.get("quote_id"),
                "reasons": reasons,
                "severity": severity,
                "followup_id": fu_id,
                "followup_subject": subject,
                "followup_body": body,
            }
        )
        await alert_service.emit(
            f"Exception: {q['vendor_name']} — {reasons[0]}" + (f" (+{len(reasons) - 1} more)" if len(reasons) > 1 else ""),
            rfq_id=rfq_id, level=severity, kind="quote_exception",
            payload={"reasons": reasons, "followup_id": fu_id},
        )

    if exceptions:
        await set_status(rfq_id, "EXCEPTION_REVIEW")
        status = "EXCEPTION_REVIEW"
    else:
        status = "AWAITING_QUOTES"
    return {"exception_queue": exceptions, "evaluated_quote_ids": sorted(evaluated), "status": status}


async def all_vendors_answered(rfq_id: str) -> bool:
    async with session_scope() as s:
        sent_vendor_ids = set(
            (await s.execute(select(SentThread.vendor_id).where(SentThread.rfq_id == rfq_id, SentThread.status == "SENT"))).scalars()
        )
        quotes = (await s.execute(select(Quote.vendor_id, Quote.created_at).where(Quote.rfq_id == rfq_id))).all()
        followups = (
            await s.execute(
                select(FollowUp.vendor_id, FollowUp.status, FollowUp.sent_at).where(
                    FollowUp.rfq_id == rfq_id, FollowUp.status.in_(["DRAFT", "APPROVED", "SENT"])
                )
            )
        ).all()
    if not sent_vendor_ids:
        return False
    latest_quote: dict[str, datetime] = {}
    for vid, created in quotes:
        if vid and (vid not in latest_quote or created > latest_quote[vid]):
            latest_quote[vid] = created
    for vid, status, sent_at in followups:
        if status in ("DRAFT", "APPROVED"):
            return False
        # a sent follow-up stays open until the vendor replies again
        if sent_at and (vid not in latest_quote or latest_quote[vid] <= sent_at):
            return False
    return sent_vendor_ids <= set(latest_quote)


async def route_after_evaluate(state: ProcurementState) -> str:
    if state.get("exception_queue"):
        return "exception_review"
    if await all_vendors_answered(state["rfq_id"]):
        return "finalize"
    return "await_quotes"


async def exception_review(state: ProcurementState) -> dict:
    """Human Checkpoint 2. Resume value: {"decisions": [{followup_id, action: send|skip, subject?, body?}]}"""
    decision = interrupt(
        {
            "checkpoint": "exception_review",
            "rfq_id": state["rfq_id"],
            "exceptions": state.get("exception_queue") or [],
        }
    )
    decisions = (decision or {}).get("decisions", []) if isinstance(decision, dict) else []
    return {"approved_followups": decisions, "exception_queue": []}


async def send_followups(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    decisions = state.get("approved_followups") or []
    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        sandbox = rfq.sandbox_redirect_email if rfq else None

    sent_any = False
    for d in decisions:
        fu_id = d.get("followup_id")
        async with session_scope() as s:
            fu = await s.get(FollowUp, fu_id) if fu_id else None
            if fu is None or fu.rfq_id != rfq_id or fu.status in ("SENT", "SKIPPED"):
                continue  # idempotent: already handled
            if d.get("action") != "send":
                fu.status = "SKIPPED"
                continue
            fu.draft_subject = d.get("subject") or fu.draft_subject
            fu.draft_body = d.get("body") or fu.draft_body
            fu.status = "APPROVED"
            fu.approved_at = datetime.now(timezone.utc)
            vendor = await s.get(Vendor, fu.vendor_id)
            thread = (
                await s.execute(select(SentThread).where(SentThread.rfq_id == rfq_id, SentThread.vendor_id == fu.vendor_id))
            ).scalar_one_or_none()
            last_in = (
                await s.execute(
                    select(InboundMessage)
                    .where(InboundMessage.rfq_id == rfq_id, InboundMessage.vendor_id == fu.vendor_id)
                    .order_by(InboundMessage.created_at.desc())
                )
            ).scalars().first()
            to = sandbox or (vendor.contact_email if vendor else None)
            if not to and last_in:
                to = last_in.from_addr
            subject, body = fu.draft_subject, fu.draft_body
            thread_id = thread.gmail_thread_id if thread else None
            in_reply_to = thread.rfc822_message_id if thread else None
            vendor_name = vendor.name if vendor else fu.vendor_id

        await alert_service.audit("followup_approved", rfq_id=rfq_id, actor="human", data={"followup_id": fu_id, "to": to})
        if not to:
            continue
        try:
            res = await gmail_service.send_message(
                to, subject, body, thread_id=thread_id, in_reply_to=in_reply_to, owner=await gmail_service.rfq_owner(rfq_id)
            )
            async with session_scope() as s:
                fu = await s.get(FollowUp, fu_id)
                fu.status, fu.sent_at, fu.gmail_message_id = "SENT", datetime.now(timezone.utc), res.gmail_message_id
            sent_any = True
            await alert_service.emit(f"Follow-up sent to {vendor_name}", rfq_id=rfq_id, level="info", kind="followup_sent")
        except Exception as exc:
            async with session_scope() as s:
                fu = await s.get(FollowUp, fu_id)
                fu.status = "FAILED"
            await alert_service.emit(f"Follow-up to {vendor_name} failed: {exc}", rfq_id=rfq_id, level="critical", kind="followup_failed")

    await set_status(rfq_id, "AWAITING_QUOTES")
    return {"approved_followups": [], "status": "AWAITING_QUOTES"}


async def route_after_followups(state: ProcurementState) -> str:
    return "finalize" if await all_vendors_answered(state["rfq_id"]) else "await_quotes"


async def best_quote(rfq_id: str) -> Optional[dict]:
    """Lowest landed cost among each vendor's latest quote (a revision replaces the earlier one)."""
    best: Optional[dict] = None
    async with session_scope() as s:
        rows = (await s.execute(
            select(Quote).where(Quote.rfq_id == rfq_id).order_by(Quote.created_at.desc())
        )).scalars().all()
    latest: dict[str, dict] = {}
    for r in rows:
        latest.setdefault(r.vendor_id or r.id, dict(r.normalized or {}))
    for q in latest.values():
        if q.get("total_landed_cost") and q.get("quote_status") in ("complete_quote", "partial_quote"):
            if best is None or q["total_landed_cost"] < best["total_landed_cost"]:
                best = q
    return best


def best_summary(best: Optional[dict]) -> str:
    if not best:
        return " No priced quotes were received."
    return f" Best landed cost: {best['vendor_name']} at {best['currency']} {best['total_landed_cost']:,.0f}."


async def finalize(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    await set_status(rfq_id, "COMPLETED")
    msg = "All vendors have responded. RFQ complete." + best_summary(await best_quote(rfq_id))
    await alert_service.emit(msg, rfq_id=rfq_id, level="success", kind="rfq_completed")
    return {"status": "COMPLETED"}
