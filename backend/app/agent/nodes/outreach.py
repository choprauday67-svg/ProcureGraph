"""draft_and_send_rfqs: tailored RFQ per approved vendor, sent idempotently through the real Gmail API."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import demo
from app.agent.common import UNTRUSTED_SYSTEM_RULES, reveals_budget, set_status, spec_summary, wrap_untrusted
from app.agent.guardrails import WEB_TAG
from app.agent.llm import text as llm_text
from app.agent.state import ProcurementState
from app.db.models import RFQ, SentThread, Vendor
from app.db.session import session_scope
from app.services import alert_service, gmail_service

log = logging.getLogger(__name__)

REQUESTED_FIELDS = [
    "Unit price (excluding tax)",
    "Applicable tax / GST rate (%)",
    "Shipping / freight cost to the delivery location",
    "Total landed cost for the full quantity",
    "Lead time (days from PO to delivery)",
    "Warranty terms",
    "Payment terms",
    "Confirmation that every listed specification is met (note any deviations)",
]


def rfq_subject(rfq_id: str, spec: dict) -> str:
    return f"[{rfq_id}] Request for Quotation: {spec.get('quantity')} x {spec.get('item')}"


async def _intro(spec: dict, vendor: dict, sender: Optional[str]) -> str:
    system = (
        "Write a 2-3 sentence professional opening paragraph for a B2B Request for Quotation email. "
        "Mention the vendor by company name and why they were selected (from the fit reasoning). "
        "No greeting line, no sign-off, no placeholders, no prices, and never mention a budget or price limit. Plain text only.\n\n" + UNTRUSTED_SYSTEM_RULES
    )
    about = f"Vendor: {vendor.get('name')} ({vendor.get('domain')})\nWhy selected: {vendor.get('fit_reasoning')}"
    user = (
        f"{wrap_untrusted(about, WEB_TAG, 2000)}\n"
        f"Requirement:\n{spec_summary(spec)}"
    )
    try:
        intro = await llm_text(system, user, temperature=0.4)
        if reveals_budget(intro, spec):
            raise ValueError("the intro mentioned the buyer's budget")
        return intro
    except Exception as exc:  # fall back to a deterministic intro; never block sending on the LLM
        log.log(logging.DEBUG if demo.in_demo() else logging.WARNING, "Intro generation failed, using template: %s", exc)
        return (
            f"We are sourcing {spec.get('quantity')} {spec.get('unit') or 'units'} of {spec.get('item')} "
            f"and would like to invite {vendor.get('name')} to submit a quotation."
        )


async def build_rfq_draft(rfq_id: str, spec: dict, vendor: dict, sender: Optional[str] = None) -> dict:
    intro = await _intro(spec, vendor, sender)
    deadline = date.today() + timedelta(days=5)
    lines = [
        f"Dear {vendor.get('name')} Sales Team,",
        "",
        intro,
        "",
        "REQUIREMENT",
        spec_summary(spec),
        "",
        "PLEASE INCLUDE IN YOUR QUOTATION",
        *[f"  {i}. {f}" for i, f in enumerate(REQUESTED_FIELDS, 1)],
        "",
        f"Kindly reply to this email (keeping the reference {rfq_id} in the subject) by "
        f"{deadline.strftime('%d %b %Y')}. Quotes may be sent in the email body, as a table, or as an "
        "attached PDF / Excel / CSV.",
        "",
        "Best regards,",
        "Procurement Team",
    ]
    return {"to": vendor.get("contact_email"), "subject": rfq_subject(rfq_id, spec), "body": "\n".join(lines)}


def sandbox_envelope(subject: str, body: str, intended: str, vendor_id: str) -> tuple[str, str]:
    """(subject, body) for an RFQ redirected to a test inbox instead of the vendor."""
    body = (
        f"[SANDBOX SAFE MODE] Intended recipient: {intended}\n"
        "Reply to this email as if you were the vendor to test the pipeline.\n"
        + "-" * 60 + "\n\n" + body
    )
    return f"{subject} (sandbox: {vendor_id[:8]})", body


async def send_one(
    rfq_id: str, vendor_id: str, draft: dict, sandbox_redirect: Optional[str]
) -> dict:
    """Claim the (rfq_id, vendor_id) slot in Postgres *before* calling Gmail so retries never double-send."""
    intended = draft["to"]
    to = sandbox_redirect or intended
    body = draft["body"]
    subject = draft["subject"]
    if sandbox_redirect:
        subject, body = sandbox_envelope(subject, body, intended, vendor_id)
    key = f"{rfq_id}:{vendor_id}"

    async with session_scope() as s:
        existing = (
            await s.execute(select(SentThread).where(SentThread.rfq_id == rfq_id, SentThread.vendor_id == vendor_id))
        ).scalar_one_or_none()
        if existing is not None:
            if existing.status == "SENT":
                return _thread_dict(existing, skipped=True)
            if existing.status == "PENDING":
                # A previous attempt may have reached Gmail before crashing: never resend blindly.
                return _thread_dict(existing, skipped=True)
            # FAILED means Gmail definitely rejected it -> safe to retry
            existing.status = "PENDING"
            existing.to_address, existing.subject, existing.body = to, subject, body
            row_id = existing.id
        else:
            row = SentThread(
                rfq_id=rfq_id, vendor_id=vendor_id, idempotency_key=key, to_address=to,
                intended_address=intended, subject=subject, body=body, status="PENDING",
            )
            s.add(row)
            try:
                await s.flush()
            except IntegrityError:
                await s.rollback()
                return {"status": "SKIPPED_DUPLICATE"}
            row_id = row.id

    try:
        res = await gmail_service.send_message(to, subject, body, owner=await gmail_service.rfq_owner(rfq_id))
    except Exception as exc:
        async with session_scope() as s:
            row = await s.get(SentThread, row_id)
            row.status, row.error = "FAILED", str(exc)[:1000]
            out = _thread_dict(row)
        await alert_service.emit(f"Failed to send RFQ to {intended}: {exc}", rfq_id=rfq_id, level="critical", kind="send_failed")
        return out

    async with session_scope() as s:
        row = await s.get(SentThread, row_id)
        row.status = "SENT"
        row.gmail_message_id = res.gmail_message_id
        row.gmail_thread_id = res.gmail_thread_id
        row.rfc822_message_id = res.rfc822_message_id
        row.sent_at = datetime.now(timezone.utc)
        return _thread_dict(row)


def _thread_dict(row: SentThread, skipped: bool = False) -> dict:
    return {
        "gmail_thread_id": row.gmail_thread_id,
        "message_id": row.rfc822_message_id,
        "gmail_message_id": row.gmail_message_id,
        "sent_at": row.sent_at.isoformat() if row.sent_at else None,
        "status": row.status,
        "to": row.to_address,
        "skipped": skipped,
        "error": row.error,
    }


async def draft_and_send_rfqs(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    spec = state["rfq_spec"]
    approved = state.get("approved_vendor_ids") or []
    await set_status(rfq_id, "SENDING")

    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        sandbox = rfq.sandbox_redirect_email if rfq else state.get("sandbox_redirect_email")
        vendors = (await s.execute(select(Vendor).where(Vendor.id.in_(approved)))).scalars().all()
        vendor_dicts = {
            v.id: {"name": v.name, "domain": v.domain, "contact_email": v.contact_email, "fit_reasoning": v.fit_reasoning}
            for v in vendors
        }

    overrides = state.get("email_drafts") or {}
    drafts: dict[str, dict] = {}
    sent: dict[str, dict] = {}
    for vid in approved:
        v = vendor_dicts.get(vid)
        if not v or not v["contact_email"]:
            await alert_service.emit(
                f"Skipped {v['name'] if v else vid}: no contact email", rfq_id=rfq_id, level="warning", kind="send_skipped"
            )
            continue
        ov = overrides.get(vid) or {}
        if ov.get("subject") and ov.get("body"):
            draft = {"to": v["contact_email"], "subject": ov["subject"], "body": ov["body"]}
            if f"[{rfq_id}]" not in draft["subject"]:
                draft["subject"] = f"[{rfq_id}] {draft['subject']}"  # keep deterministic correlation tag
        else:
            draft = await build_rfq_draft(rfq_id, spec, v)
        drafts[vid] = {**draft, "approved": True}
        sent[vid] = await send_one(rfq_id, vid, draft, sandbox)

    ok = sum(1 for t in sent.values() if t["status"] == "SENT")
    await set_status(rfq_id, "AWAITING_QUOTES")
    await alert_service.emit(
        f"Sent {ok} RFQ email(s){' to sandbox inbox ' + sandbox if sandbox else ''}. Listening for replies.",
        rfq_id=rfq_id, level="success" if ok else "critical", kind="rfqs_sent",
    )
    await alert_service.audit("rfqs_sent", rfq_id=rfq_id, data={"sent": sent})
    return {"email_drafts": drafts, "sent_threads": sent, "status": "AWAITING_QUOTES"}
