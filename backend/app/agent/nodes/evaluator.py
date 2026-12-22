"""evaluate_quotes + Human Checkpoint 2 (exception review) + follow-up dispatch.

All routing decisions here are made by code over typed NormalizedQuote fields. Vendor text can only
influence the *content* of a follow-up draft, which a human reviews before it is sent.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from langgraph.types import interrupt
from sqlalchemy import select

from app.agent.common import set_status, spec_summary
from app.agent.llm import text as llm_text
from app.agent.state import ProcurementState
from app.config import get_settings
from app.db.models import RFQ, FollowUp, InboundMessage, Quote, SentThread, Vendor
from app.db.session import session_scope
from app.services import alert_service, gmail_service
from app.services.costing import FxTable, delivery_overrun_days, rank_quotes

log = logging.getLogger(__name__)

FIELD_LABELS = {
    "unit_price": "unit price (excluding tax)",
    "tax_rate_percent": "applicable tax / GST rate",
    "shipping_cost": "shipping / freight cost to the delivery location",
    "lead_time_days": "lead time in days",
    "warranty_terms": "warranty terms",
    "payment_terms": "payment terms",
}


CONFIRM_FIGURES = "Please confirm your unit price, tax, shipping and total for the full quantity"


def quote_issues(
    q: dict, spec: dict, *, fx: Optional[FxTable] = None, needed_by: Optional[date] = None,
    quoted_on: Optional[date] = None,
) -> list[tuple[str, str, bool]]:
    """[(reason shown to the buyer, what to ask the vendor, is critical)]. Every comparison is plain code."""
    issues: list[tuple[str, str, bool]] = []

    def add(reason: str, ask: Optional[str] = None, critical: bool = False) -> None:
        issues.append((reason, ask or reason, critical))

    status = q.get("quote_status")
    if status == "declined":
        return []
    if q.get("extraction_failed"):
        return [("Could not read this reply automatically: check the original email",
                 "We could not open or read your quotation. Please resend it as text, PDF or Excel", True)]
    if status == "clarification_needed":
        add("Vendor needs clarification before quoting", critical=True)
    elif any(n.startswith("Vendor question:") for n in q.get("anomalies_or_notes") or []):
        add("Vendor asked a question")

    budget, unit = spec.get("target_budget_per_unit"), q.get("unit_price")
    if budget and unit is not None:
        spec_cur, q_cur = (spec.get("currency") or "").upper(), (q.get("currency") or "").upper()
        rate = 1.0 if not spec_cur or not q_cur else (fx or get_settings().fx).rate(q_cur, spec_cur)
        if rate is None:
            add(f"Quoted in {q_cur}, budget is in {spec_cur}: verify conversion", f"Please also quote in {spec_cur}")
        elif unit * rate > budget:
            pct = (unit * rate - budget) / budget * 100
            converted = f" (about {spec_cur} {unit * rate:,.0f})" if rate != 1.0 else ""
            add(f"Over budget: {q_cur} {unit:,.0f}/unit{converted} vs target {budget:,.0f} (+{pct:.1f}%)",
                "Price: ask for their best price for the full volume", pct > 15)

    deadline, lead = spec.get("deadline_days"), q.get("lead_time_days")
    if lead is not None:
        if deadline and lead > deadline:
            add(f"Lead time {lead} days exceeds required {deadline} days", critical=True)
        elif needed_by and quoted_on:
            late = delivery_overrun_days(needed_by=needed_by, quoted_on=quoted_on, lead_time_days=lead)
            if late > 0:
                add(f"Lead time {lead} days from {quoted_on:%d %b} arrives {late} day(s) after {needed_by:%d %b %Y}",
                    f"Delivery is needed by {needed_by:%d %b %Y}: ask whether that is possible", True)

    missing = q.get("missing_fields") or []
    if missing:
        add("Missing: " + ", ".join(FIELD_LABELS.get(f, f) for f in missing))
    if q.get("quantity_matches") is False:
        add(f"Quoted for {q.get('quantity')} units instead of {spec.get('quantity')}",
            f"Please quote for the full {spec.get('quantity')} units")
    for d in q.get("discrepancies") or []:
        add(d, f"{d}. Please confirm the correct figure")
    if unit is not None and not q.get("specs_matched"):
        add("Offer does not confirm all required specifications")
    if q.get("unverified_numbers"):
        add("Not found in the vendor's reply, verify manually: " + ", ".join(q["unverified_numbers"]), CONFIRM_FIGURES)
    if q.get("injection_suspected"):
        add("Reply contains text aimed at an AI system: verify every figure against the original", CONFIRM_FIGURES, True)
    if (q.get("confidence_score") or 0) < 0.5 and status != "clarification_needed":
        add(f"Low extraction confidence ({q.get('confidence_score')}): verify manually", CONFIRM_FIGURES)
    return issues


def assess_quote(q: dict, spec: dict, **kw) -> tuple[list[str], str]:
    """Return (reasons, severity). Empty reasons == quote is acceptable."""
    issues = quote_issues(q, spec, **kw)
    return [i[0] for i in issues], "critical" if any(i[2] for i in issues) else "warning"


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
    shareable = {k: v for k, v in spec.items() if k != "target_budget_per_unit"}  # the model can't leak what it never sees
    user = (
        f"Supplier: {q.get('vendor_name')}\nRequirement:\n{spec_summary(shareable)}\n\n"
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


def quote_dict(row: Quote) -> dict:
    return {**(row.normalized or {}), "quote_id": row.id, "inbound_message_id": row.inbound_message_id,
            "version": row.version, "is_latest": row.is_latest}


async def quotes_to_evaluate(rfq_id: str, evaluated: set[str]) -> tuple[list[tuple[dict, Optional[date]]], set[str]]:
    """([(quote, date received)], ids of all stored quotes), read from the database.

    The database rather than graph state is the source of truth, so a quote stored just before a crash, or
    outside the graph, is still evaluated. Superseded versions are skipped.
    """
    async with session_scope() as s:
        rows = (await s.execute(
            select(Quote, InboundMessage.received_at)
            .outerjoin(InboundMessage, InboundMessage.id == Quote.inbound_message_id)
            .where(Quote.rfq_id == rfq_id).order_by(Quote.created_at)
        )).all()
    todo = [
        (quote_dict(q), (received or q.created_at).date()) for q, received in rows
        if q.id not in evaluated and (q.is_latest or (q.normalized or {}).get("extraction_failed"))
    ]
    return todo, {q.id for q, _ in rows}


async def evaluate_quotes(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    spec = state["rfq_spec"]
    evaluated = set(state.get("evaluated_quote_ids") or [])
    new_quotes, all_ids = await quotes_to_evaluate(rfq_id, evaluated)
    evaluated |= all_ids
    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        needed_by = None
        if rfq and rfq.created_at and spec.get("deadline_days"):
            needed_by = rfq.created_at.date() + timedelta(days=spec["deadline_days"])

    exceptions: list[dict] = list(state.get("exception_queue") or [])
    for q, quoted_on in new_quotes:
        if q.get("quote_status") == "declined":
            await alert_service.emit(f"{q['vendor_name']} declined to quote", rfq_id=rfq_id, level="info", kind="quote_declined")
            continue
        if q.get("sender_verified") is False:
            # Nobody we contacted, so there is no vendor to follow up with: the buyer decides.
            await alert_service.emit(
                f"{q['vendor_name']} replied to {rfq_id} but isn't one of your approved vendors. "
                "Their quote is shown but not ranked.",
                rfq_id=rfq_id, level="critical", kind="unknown_sender", payload={"quote_id": q["quote_id"]},
            )
            continue
        issues = quote_issues(q, spec, needed_by=needed_by, quoted_on=quoted_on)
        if not issues:
            continue
        reasons = [i[0] for i in issues]
        severity = "critical" if any(i[2] for i in issues) else "warning"
        async with session_scope() as s:
            existing = (await s.execute(select(FollowUp).where(FollowUp.quote_id == q["quote_id"]))).scalars().first()
        if existing is not None:  # this node ran before and was interrupted
            if existing.status != "DRAFT":
                continue
            fu_id, subject, body = existing.id, existing.draft_subject, existing.draft_body
        else:
            asks = list(dict.fromkeys(i[1] for i in issues))
            subject, body = await draft_followup(spec, q, asks, rfq_id)
            async with session_scope() as s:
                fu = FollowUp(
                    rfq_id=rfq_id, vendor_id=q["vendor_id"], quote_id=q["quote_id"],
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
                "quote_id": q["quote_id"],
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

    unsure: list[str] = []
    outdated: list[str] = []
    for d in decisions:
        fu_id = d.get("followup_id")
        async with session_scope() as s:
            fu = await s.get(FollowUp, fu_id) if fu_id else None
            if fu is None or fu.rfq_id != rfq_id or fu.status in ("SENT", "SKIPPED"):
                continue  # idempotent: already handled
            if fu.status == "APPROVED":
                # A previous attempt stopped between claiming this and recording the result, so Gmail may
                # already have sent it. Never resend blindly.
                fu.status = "FAILED"
                unsure.append(fu.vendor_id)
                continue
            if d.get("action") != "send":
                fu.status = "SKIPPED"
                continue
            quote = await s.get(Quote, fu.quote_id) if fu.quote_id else None
            if quote is not None and not quote.is_latest and not (quote.normalized or {}).get("extraction_failed"):
                fu.status = "SKIPPED"  # it asks about a quote the vendor has already replaced
                outdated.append((quote.normalized or {}).get("vendor_name") or fu.vendor_id)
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
            async with session_scope() as s:
                (await s.get(FollowUp, fu_id)).status = "FAILED"
            await alert_service.emit(f"Follow-up to {vendor_name} not sent: no email address", rfq_id=rfq_id,
                                     level="critical", kind="followup_failed")
            continue
        try:
            res = await gmail_service.send_message(
                to, subject, body, thread_id=thread_id, in_reply_to=in_reply_to, owner=await gmail_service.rfq_owner(rfq_id)
            )
            async with session_scope() as s:
                fu = await s.get(FollowUp, fu_id)
                fu.status, fu.sent_at, fu.gmail_message_id = "SENT", datetime.now(timezone.utc), res.gmail_message_id
                fu.rfc822_message_id = res.rfc822_message_id
            await alert_service.emit(f"Follow-up sent to {vendor_name}", rfq_id=rfq_id, level="info", kind="followup_sent")
        except Exception as exc:
            async with session_scope() as s:
                fu = await s.get(FollowUp, fu_id)
                fu.status = "FAILED"
            await alert_service.emit(f"Follow-up to {vendor_name} failed: {exc}", rfq_id=rfq_id, level="critical", kind="followup_failed")

    for name in outdated:
        await alert_service.emit(f"Follow-up to {name} not sent: they have since sent a revised quote",
                                 rfq_id=rfq_id, level="info", kind="followup_outdated")
    if unsure:
        await alert_service.emit(
            f"{len(unsure)} follow-up(s) were interrupted while sending. Check your Gmail Sent folder before resending.",
            rfq_id=rfq_id, level="critical", kind="followup_failed")

    await set_status(rfq_id, "AWAITING_QUOTES")
    return {"approved_followups": [], "status": "AWAITING_QUOTES"}


async def route_after_followups(state: ProcurementState) -> str:
    new, _ = await quotes_to_evaluate(state["rfq_id"], set(state.get("evaluated_quote_ids") or []))
    if new:  # replies parsed while the review was open
        return "evaluate_quotes"
    return "finalize" if await all_vendors_answered(state["rfq_id"]) else "await_quotes"


async def best_quote(rfq_id: str) -> Optional[dict]:
    """The best of each vendor's latest quote, compared in the RFQ's currency (see costing.rank_quotes)."""
    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        rows = (await s.execute(select(Quote).where(Quote.rfq_id == rfq_id, Quote.is_latest.is_(True)))).scalars().all()
    spec = (rfq.rfq_spec if rfq else None) or {}
    ranked = rank_quotes([quote_dict(r) for r in rows], spec.get("currency"), get_settings().fx)
    return next((q for q in ranked if q["is_best"]), None)


def best_summary(best: Optional[dict]) -> str:
    if not best:
        return " No comparable priced quotes were received."
    converted = ""
    if best.get("base_currency") and best["base_currency"] != best["currency"]:
        converted = f" (about {best['base_currency']} {best['total_in_base_currency']:,.0f})"
    return f" Best landed cost: {best['vendor_name']} at {best['currency']} {best['total_landed_cost']:,.0f}{converted}."


async def finalize(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    await set_status(rfq_id, "COMPLETED")
    msg = "All vendors have responded. RFQ complete." + best_summary(await best_quote(rfq_id))
    await alert_service.emit(msg, rfq_id=rfq_id, level="success", kind="rfq_completed")
    return {"status": "COMPLETED"}
