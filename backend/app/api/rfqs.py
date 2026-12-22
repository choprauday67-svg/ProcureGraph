"""RFQ lifecycle routes, including both human-in-the-loop checkpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import runner
from app.agent.common import new_rfq_id
from app.agent.run_lock import exclusive
from app.agent.nodes.evaluator import ANSWER_PLACEHOLDER, best_quote, best_summary, quote_dict
from app.agent.nodes.outreach import build_rfq_draft
from app.api.deps import current_user, live_only, require_rfq_owner
from app.config import get_settings
from app.db.models import RFQ, AuditEvent, FollowUp, InboundMessage, Quote, SentThread, Vendor
from app.db.session import get_checkpointer, get_session
from app.services import alert_service, gmail_service
from app.services.costing import rank_quotes
from app.services.search_service import registered_domain

router = APIRouter(prefix="/api/rfqs", tags=["rfqs"], dependencies=[Depends(require_rfq_owner)])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class CreateRFQ(BaseModel):
    prompt: str = Field(min_length=10, max_length=4000)
    sandbox_redirect_email: Optional[EmailStr] = None


class VendorPatch(BaseModel):
    contact_email: Optional[EmailStr] = None
    name: Optional[str] = None


class ManualVendor(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    contact_email: EmailStr
    website: Optional[str] = None


class DraftOverride(BaseModel):
    subject: str
    body: str


class ApproveVendors(BaseModel):
    vendor_ids: list[str] = Field(min_length=1)
    drafts: dict[str, DraftOverride] = Field(default_factory=dict)
    sandbox_redirect_email: Optional[EmailStr] = None
    sandbox_enabled: bool = True


class PreviewDrafts(BaseModel):
    vendor_ids: list[str] = Field(min_length=1, max_length=25)


class FollowUpDecision(BaseModel):
    followup_id: str
    action: str = Field(pattern="^(send|skip)$")
    subject: Optional[str] = Field(default=None, max_length=500)
    body: Optional[str] = Field(default=None, max_length=20_000)


class ResolveExceptions(BaseModel):
    decisions: list[FollowUpDecision] = Field(max_length=100)


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------
def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def rfq_summary(r: RFQ) -> dict:
    return {
        "id": r.id, "raw_prompt": r.raw_prompt, "status": r.status, "rfq_spec": r.rfq_spec,
        "sandbox_redirect_email": r.sandbox_redirect_email, "error": r.error,
        "created_at": _iso(r.created_at), "updated_at": _iso(r.updated_at),
    }


def vendor_dict(v: Vendor) -> dict:
    return {
        "vendor_id": v.id, "name": v.name, "website": v.website, "domain": v.domain,
        "contact_email": v.contact_email, "contact_source_url": v.contact_source_url,
        "bulk_fit_score": v.bulk_fit_score, "fit_reasoning": v.fit_reasoning,
        "source_urls": v.source_urls or [], "approved": v.approved, "approved_at": _iso(v.approved_at),
        "manually_added": v.manually_added,
    }


_MATCHED_BY = {"thread": "matched by thread", "headers": "matched by reply headers", "tag_sender": "matched by RFQ tag and sender",
               "tag_unknown_sender": "unknown sender using the RFQ tag"}


def audit_detail(a: AuditEvent) -> str:
    """One readable line per audit event; the full data stays in the database."""
    d = a.data or {}
    if a.event == "vendors_approved":
        return f"{len(d.get('vendor_ids') or [])} vendors, " + (f"sandbox inbox {d['sandbox']}" if d.get("sandbox") else "sent live")
    if a.event == "rfqs_sent":
        return ", ".join(f"{t.get('status', '').lower()} to {t.get('to')}" for t in (d.get("sent") or {}).values())
    if a.event == "reply_captured":
        return " · ".join(filter(None, [d.get("from"), _MATCHED_BY.get(d.get("match_method"), ""),
                                        ", ".join(d.get("attachments") or [])]))
    if a.event == "quote_parsed":
        q = d.get("quote") or {}
        total = f"landed {q.get('currency')} {q['total_landed_cost']:,.0f}" if q.get("total_landed_cost") is not None else "no total"
        return f"{q.get('vendor_name')} v{q.get('version', 1)}, {total}"
    if a.event == "exceptions_resolved":
        return ", ".join(x.get("action", "") for x in d.get("decisions") or [])
    if a.event == "followup_approved":
        return f"to {d.get('to')}"
    return ""


async def _get_rfq(s: AsyncSession, rfq_id: str) -> RFQ:
    rfq = await s.get(RFQ, rfq_id)
    if rfq is None:
        raise HTTPException(404, "RFQ not found")
    return rfq


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@router.post("", status_code=201, dependencies=[Depends(live_only)])
async def create_rfq(body: CreateRFQ, s: AsyncSession = Depends(get_session), user: str = Depends(current_user)):
    rfq_id = new_rfq_id()
    while await s.get(RFQ, rfq_id) is not None:
        rfq_id = new_rfq_id()
    rfq = RFQ(
        id=rfq_id, user_id=user, raw_prompt=body.prompt.strip(),
        sandbox_redirect_email=str(body.sandbox_redirect_email) if body.sandbox_redirect_email else None,
        status="INTAKE",
    )
    s.add(rfq)
    await s.commit()
    await alert_service.audit("rfq_created", rfq_id=rfq_id, actor="human",
                              data={"prompt": rfq.raw_prompt, "sandbox": rfq.sandbox_redirect_email})
    runner.start(rfq_id, runner.initial_state(rfq))
    return rfq_summary(rfq)


@router.get("")
async def list_rfqs(s: AsyncSession = Depends(get_session), user: str = Depends(current_user)):
    rows = (
        await s.execute(select(RFQ).where(RFQ.user_id == user).order_by(RFQ.created_at.desc()).limit(200))
    ).scalars().all()
    return [rfq_summary(r) for r in rows]


@router.get("/{rfq_id}")
async def get_rfq(rfq_id: str, s: AsyncSession = Depends(get_session)):
    rfq = await _get_rfq(s, rfq_id)
    vendors = (await s.execute(select(Vendor).where(Vendor.rfq_id == rfq_id).order_by(Vendor.bulk_fit_score.desc()))).scalars().all()
    threads = (await s.execute(select(SentThread).where(SentThread.rfq_id == rfq_id))).scalars().all()
    quotes = (await s.execute(select(Quote).where(Quote.rfq_id == rfq_id).order_by(Quote.created_at))).scalars().all()
    followups = (await s.execute(select(FollowUp).where(FollowUp.rfq_id == rfq_id).order_by(FollowUp.created_at))).scalars().all()
    inbound = (await s.execute(select(InboundMessage).where(InboundMessage.rfq_id == rfq_id).order_by(InboundMessage.created_at))).scalars().all()

    audits = (await s.execute(select(AuditEvent).where(AuditEvent.rfq_id == rfq_id).order_by(AuditEvent.created_at.desc()).limit(100))).scalars().all()

    paused = None
    interrupts: list = []
    try:
        snap = await runner.snapshot(rfq_id)
        paused = snap.next[0] if snap and snap.next else None
        for t in (snap.tasks if snap else []):
            for i in getattr(t, "interrupts", []) or []:
                interrupts.append(i.value)
    except Exception:
        pass

    return {
        **rfq_summary(rfq),
        "paused_at": paused,
        "busy": runner.is_busy(rfq_id),
        "interrupts": interrupts,
        "vendors": [vendor_dict(v) for v in vendors],
        "sent_threads": [
            {"vendor_id": t.vendor_id, "to": t.to_address, "intended": t.intended_address, "subject": t.subject, "body": t.body,
             "status": t.status, "gmail_thread_id": t.gmail_thread_id, "sent_at": _iso(t.sent_at), "error": t.error}
            for t in threads
        ],
        # Every version, oldest first. Totals, rank and is_best are computed here, never in the browser.
        "quotes": rank_quotes(
            [{**quote_dict(q), "created_at": _iso(q.created_at)} for q in quotes],
            (rfq.rfq_spec or {}).get("currency"), get_settings().fx,
        ),
        "follow_ups": [
            {"followup_id": f.id, "vendor_id": f.vendor_id, "quote_id": f.quote_id, "reasons": f.reasons,
             "subject": f.draft_subject, "body": f.draft_body, "status": f.status,
             "approved_at": _iso(f.approved_at), "sent_at": _iso(f.sent_at)}
            for f in followups
        ],
        "inbound_messages": [
            {"id": m.id, "vendor_id": m.vendor_id, "from": m.from_addr, "subject": m.subject,
             "received_at": _iso(m.received_at), "detected_format": m.detected_format,
             "attachments": m.attachments_meta, "processed": m.processed, "kind": m.kind,
             "match_method": m.match_method}
            for m in inbound
        ],
        "audit": [{"id": a.id, "actor": a.actor, "event": a.event, "at": _iso(a.created_at), "detail": audit_detail(a)}
                  for a in audits],
    }


@router.patch("/{rfq_id}/vendors/{vendor_id}", dependencies=[Depends(live_only)])
async def patch_vendor(rfq_id: str, vendor_id: str, body: VendorPatch, s: AsyncSession = Depends(get_session)):
    v = await s.get(Vendor, vendor_id)
    if v is None or v.rfq_id != rfq_id:
        raise HTTPException(404, "Vendor not found")
    if body.contact_email is not None:
        v.contact_email = str(body.contact_email).lower()
        v.contact_source_url = "manual edit"
    if body.name:
        v.name = body.name
    await s.flush()
    await alert_service.audit("vendor_edited", rfq_id=rfq_id, actor="human", data={"vendor_id": vendor_id, **body.model_dump(mode="json")})
    return vendor_dict(v)


@router.post("/{rfq_id}/vendors", status_code=201, dependencies=[Depends(live_only)])
async def add_vendor(rfq_id: str, body: ManualVendor, s: AsyncSession = Depends(get_session)):
    await _get_rfq(s, rfq_id)
    email = str(body.contact_email).lower()
    domain = registered_domain(body.website) if body.website else registered_domain(email.split("@")[1])
    existing = (await s.execute(select(Vendor).where(Vendor.rfq_id == rfq_id, Vendor.domain == domain))).scalar_one_or_none()
    if existing:
        existing.contact_email = email
        v = existing
    else:
        v = Vendor(
            rfq_id=rfq_id, name=body.name, website=body.website or f"https://{domain}", domain=domain,
            contact_email=email, contact_source_url="manually added", bulk_fit_score=0,
            fit_reasoning="Added manually by the buyer.", manually_added=True, source_urls=[],
        )
        s.add(v)
    await s.flush()
    await alert_service.audit("vendor_added", rfq_id=rfq_id, actor="human", data={"vendor_id": v.id, "email": email})
    return vendor_dict(v)


@router.post("/{rfq_id}/preview-drafts", dependencies=[Depends(live_only)])
async def preview_drafts(rfq_id: str, body: PreviewDrafts, s: AsyncSession = Depends(get_session)):
    rfq = await _get_rfq(s, rfq_id)
    vendors = (await s.execute(select(Vendor).where(Vendor.rfq_id == rfq_id, Vendor.id.in_(body.vendor_ids)))).scalars().all()
    out = {}
    for v in vendors:
        out[v.id] = await build_rfq_draft(
            rfq_id, rfq.rfq_spec, {"name": v.name, "domain": v.domain, "contact_email": v.contact_email, "fit_reasoning": v.fit_reasoning}
        )
    return out


@router.post("/{rfq_id}/approve-vendors", dependencies=[Depends(live_only)])
async def approve_vendors(
    rfq_id: str, body: ApproveVendors, s: AsyncSession = Depends(get_session), user: str = Depends(current_user)
):
    rfq = await _get_rfq(s, rfq_id)
    if await runner.paused_at(rfq_id) != "draft_and_send_rfqs":
        raise HTTPException(409, f"RFQ is not awaiting vendor approval (status {rfq.status})")
    status = await gmail_service.connection_status(user)
    if not status.get("connected"):
        raise HTTPException(400, "Connect Gmail before sending RFQs")

    vendors = (await s.execute(select(Vendor).where(Vendor.rfq_id == rfq_id, Vendor.id.in_(body.vendor_ids)))).scalars().all()
    if len(vendors) != len(set(body.vendor_ids)):
        raise HTTPException(400, "Unknown vendor id in approval list")
    no_email = [v.name for v in vendors if not v.contact_email]
    if no_email:
        raise HTTPException(400, f"Add a contact email for: {', '.join(no_email)}")

    settings = get_settings()
    if settings.sandbox_only and not body.sandbox_enabled:
        raise HTTPException(
            400, "Live sending is locked (SANDBOX_ONLY=true in backend/.env). Keep Sandbox Safe Mode on."
        )
    if body.sandbox_enabled:
        target = body.sandbox_redirect_email or rfq.sandbox_redirect_email
        if not target:
            raise HTTPException(400, "Sandbox Safe Mode is on: provide a redirect email")
        if not gmail_service.sandbox_allowed(str(target), status.get("email", "")):
            raise HTTPException(
                400,
                f"{target} isn't an allowed test inbox. Use your connected Gmail ({status.get('email')}) "
                "or add it to SANDBOX_ALLOWED_RECIPIENTS in backend/.env.",
            )
        rfq.sandbox_redirect_email = str(target)
    else:
        rfq.sandbox_redirect_email = None

    now = datetime.now(timezone.utc)
    for v in vendors:
        v.approved, v.approved_at = True, now
    await s.commit()

    await alert_service.audit(
        "vendors_approved", rfq_id=rfq_id, actor="human",
        data={"vendor_ids": body.vendor_ids, "sandbox": rfq.sandbox_redirect_email, "approved_at": now.isoformat(),
              "edited_drafts": list(body.drafts)},
    )
    try:
        await runner.update_state(
            rfq_id,
            {
                "approved_vendor_ids": body.vendor_ids,
                "sandbox_redirect_email": rfq.sandbox_redirect_email,
                "email_drafts": {vid: d.model_dump() for vid, d in body.drafts.items()},
            },
            expect="draft_and_send_rfqs",
        )
    except runner.RFQBusy as exc:
        raise HTTPException(409, "These vendors were already approved, or the RFQ is still running") from exc
    runner.resume_after_vendor_approval(rfq_id)
    return {"ok": True, "approved": len(vendors), "sandbox_redirect_email": rfq.sandbox_redirect_email}


@router.post("/{rfq_id}/exceptions/resolve")
async def resolve_exceptions(rfq_id: str, body: ResolveExceptions, s: AsyncSession = Depends(get_session)):
    await _get_rfq(s, rfq_id)
    if await runner.paused_at(rfq_id) != "exception_review":
        raise HTTPException(409, "RFQ is not awaiting exception review")
    for d in body.decisions:
        if d.action != "send":
            continue
        fu = await s.get(FollowUp, d.followup_id)
        text = d.body if d.body is not None else (fu.draft_body if fu else "")
        if ANSWER_PLACEHOLDER in text:
            raise HTTPException(400, "Fill in your answers to the vendor's questions before sending this follow-up.")
    await alert_service.audit(
        "exceptions_resolved", rfq_id=rfq_id, actor="human",
        data={"decisions": [d.model_dump() for d in body.decisions], "at": datetime.now(timezone.utc).isoformat()},
    )
    runner.resume_after_review(rfq_id, [d.model_dump() for d in body.decisions])
    return {"ok": True}


@router.post("/{rfq_id}/retry", dependencies=[Depends(live_only)])
async def retry(rfq_id: str):
    """Continue a failed run from the step that failed."""
    try:
        started = await runner.retry_failed(rfq_id)
    except runner.RFQBusy as exc:
        raise HTTPException(409, "RFQ is running; try again shortly") from exc
    if not started:
        raise HTTPException(409, "This request isn't stopped, so there is nothing to retry")
    await alert_service.audit("run_retried", rfq_id=rfq_id, actor="human")
    return {"ok": True}


@router.post("/{rfq_id}/complete")
async def complete(rfq_id: str, s: AsyncSession = Depends(get_session)):
    rfq = await _get_rfq(s, rfq_id)
    try:
        async with exclusive(rfq_id, wait_seconds=0):
            rfq.status = "COMPLETED"
            await s.commit()
    except runner.RFQBusy as exc:
        raise HTTPException(409, "RFQ is running; try again shortly") from exc
    best = await best_quote(rfq_id)
    await alert_service.audit("rfq_closed_manually", rfq_id=rfq_id, actor="human",
                              data={"best_quote_id": best.get("quote_id") if best else None})
    await alert_service.emit("RFQ closed manually." + best_summary(best), rfq_id=rfq_id, level="success",
                             kind="rfq_completed")
    return {"ok": True, "best": best}


@router.delete("/{rfq_id}", dependencies=[Depends(live_only)])
async def delete_rfq(rfq_id: str, s: AsyncSession = Depends(get_session)):
    await _get_rfq(s, rfq_id)
    try:
        async with exclusive(rfq_id, wait_seconds=0):
            await s.execute(delete(RFQ).where(RFQ.id == rfq_id))
            await s.commit()
    except runner.RFQBusy as exc:
        raise HTTPException(409, "RFQ is running; try again shortly") from exc
    try:
        await get_checkpointer().adelete_thread(rfq_id)
    except Exception:
        pass
    return {"ok": True}
