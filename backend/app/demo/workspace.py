"""Create, reset, clean up and play a visitor's private demo workspace.

Every visitor gets their own demo user, so two people trying the demo at once can't use up or change each
other's data, and the normal per-user isolation applies unchanged.
"""
from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select

from app import demo
from app.agent import runner
from app.agent.common import new_rfq_id
from app.agent.graph import unprocessed_inbound_ids
from app.agent.nodes.evaluator import quote_issues
from app.agent.nodes.outreach import build_rfq_draft, sandbox_envelope
from app.agent.nodes.parser import extract_payload, finalize_quote, quote_alert
from app.agent.run_lock import exclusive
from app.agent.state import QuoteExtraction
from app.db.models import RFQ, Alert, Attachment, AuditEvent, FollowUp, InboundMessage, Quote, SentThread, User, Vendor
from app.db.session import session_scope
from app.demo import DEMO_EMAIL, DEMO_LIKE
from app.demo.scenarios import FOLLOW_UP_BODY, PROMPT, SEEDED, SIMULATED, SPEC, VENDORS, DemoReply, reply_key, thread_id
from app.services import gmail_listener

log = logging.getLogger(__name__)

WORKSPACE_HOURS = 24
MAX_WORKSPACES = 300


class DemoExhausted(RuntimeError):
    """Every simulated reply has been played."""


async def open_workspace(current: Optional[str]) -> tuple[str, str]:
    """(user, rfq_id). A returning visitor keeps their workspace; otherwise a new one is created."""
    now = datetime.now(timezone.utc)
    async with session_scope() as s:
        user = await s.get(User, current) if demo.is_demo(current) else None
        if user is None:
            user = User(email=f"demo+{secrets.token_hex(8)}@procuregraph.local", name="Guest demo")
            s.add(user)
        user.last_login_at = now
        email = user.email
        rfq_id = await _rfq_id(s, email)
    return email, rfq_id or await _seed(email)


async def _rfq_id(s, user: str) -> Optional[str]:
    q = select(RFQ.id).where(RFQ.user_id == user).order_by(RFQ.created_at.desc()).limit(1)
    return (await s.execute(q)).scalar_one_or_none()


async def reset_workspace(user: str) -> str:
    """Throw this visitor's data away and start the story again."""
    async with session_scope() as s:
        old = await _rfq_id(s, user)
    if old:
        async with exclusive(old, wait_seconds=10):
            await _delete_rfqs([old])
    return await _seed(user)


async def _delete_rfqs(rfq_ids: list[str]) -> None:
    async with session_scope() as s:
        await s.execute(delete(RFQ).where(RFQ.id.in_(rfq_ids)))  # everything else about them cascades
    saver = runner.get_graph().checkpointer
    for rfq_id in rfq_ids:
        await saver.adelete_thread(rfq_id)


async def purge_workspaces(batch: int = 25) -> int:
    """Delete workspaces idle for a day, and the least recently used ones over the cap. Only ever touches demo users."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=WORKSPACE_HOURS)
    async with session_scope() as s:
        rows = (await s.execute(
            select(User.email, User.last_login_at).where(User.email.like(DEMO_LIKE)).order_by(User.last_login_at.desc())
        )).all()
        stale = [e for i, (e, seen) in enumerate(rows) if demo.is_demo(e) and (i >= MAX_WORKSPACES or seen < cutoff)][-batch:]
        if not stale:
            return 0
        rfq_ids = list((await s.execute(select(RFQ.id).where(RFQ.user_id.in_(stale)))).scalars())
    await _delete_rfqs(rfq_ids)
    async with session_scope() as s:
        await s.execute(delete(User).where(User.email.in_(stale)))
    log.info("Removed %d old demo workspaces", len(stale))
    return len(stale)


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------
async def _seed(user: str) -> str:
    """Write the workspace as if the request had been running for two days, then park the graph at human review."""
    demo.enter(user)
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=2)
    sent_at = start + timedelta(minutes=11)
    received = dict(zip((r.key for r in SEEDED), (
        start + timedelta(hours=5), start + timedelta(hours=7), start + timedelta(hours=22), now - timedelta(hours=3))))

    rfq_id = new_rfq_id()
    async with session_scope() as s:
        while await s.get(RFQ, rfq_id) is not None:
            rfq_id = new_rfq_id()

    vendors = {v.slug: Vendor(
        id=str(uuid.uuid4()), rfq_id=rfq_id, name=v.name, website=f"https://{v.domain}", domain=v.domain,
        contact_email=v.email, contact_source_url=f"https://{v.domain}/contact", bulk_fit_score=v.score,
        fit_reasoning=v.reasoning, source_urls=[f"https://{v.domain}/bulk"], approved=v.approved,
        approved_at=start + timedelta(minutes=10) if v.approved else None, created_at=start + timedelta(minutes=2),
    ) for v in VENDORS}
    approved = [v for v in VENDORS if v.approved]

    alerts: list[Alert] = []
    audits: list[AuditEvent] = []

    def alert(at: datetime, message: str, level: str, kind: str) -> None:
        alerts.append(Alert(rfq_id=rfq_id, user_email=user, level=level, kind=kind, message=message, payload={},
                            read=True, created_at=at))

    def audit(at: datetime, event: str, actor: str, data: dict) -> None:
        audits.append(AuditEvent(rfq_id=rfq_id, actor=actor, event=event, data=data, created_at=at))

    audit(start, "rfq_created", "human", {"prompt": PROMPT, "sandbox": DEMO_EMAIL})
    audit(start + timedelta(seconds=20), "spec_parsed", "system", SPEC)
    alert(start + timedelta(minutes=2), f"Discovered {len(VENDORS)} vendors ({len(VENDORS)} with a published contact email). "
          "Review and approve.", "warning", "checkpoint_vendor_approval")
    audit(start + timedelta(minutes=10), "vendors_approved", "human",
          {"vendor_ids": [vendors[v.slug].id for v in approved], "sandbox": DEMO_EMAIL})

    threads: list[SentThread] = []
    for v in approved:
        row = vendors[v.slug]
        draft = await build_rfq_draft(rfq_id, SPEC, {"name": v.name, "domain": v.domain, "contact_email": v.email,
                                                     "fit_reasoning": v.reasoning})
        subject, body = sandbox_envelope(draft["subject"], draft["body"], v.email, row.id)
        threads.append(SentThread(
            rfq_id=rfq_id, vendor_id=row.id, idempotency_key=f"{rfq_id}:{row.id}", to_address=DEMO_EMAIL,
            intended_address=v.email, subject=subject, body=body, status="SENT", gmail_thread_id=thread_id(rfq_id, v.slug),
            gmail_message_id=f"demo-rfq-{v.slug}", rfc822_message_id=f"<rfq.{v.slug}.{rfq_id}@demo.procuregraph.local>",
            sent_at=sent_at, created_at=sent_at))
    alert(sent_at, f"Sent {len(threads)} RFQ email(s) to sandbox inbox {DEMO_EMAIL}. Listening for replies.", "success", "rfqs_sent")
    audit(sent_at, "rfqs_sent", "system", {"sent": {t.vendor_id: {"to": t.to_address, "status": "SENT"} for t in threads}})

    inbound: list[InboundMessage] = []
    files: list[Attachment] = []
    quotes: dict[str, Quote] = {}  # vendor slug -> latest
    history: list[Quote] = []
    for r in SEEDED:
        at, v = received[r.key], vendors[r.vendor]
        quote, msg, atts = _seed_reply(r, rfq_id, user, at, v, quotes.get(r.vendor))
        quotes[r.vendor] = quote
        history.append(quote)
        inbound.append(msg)
        files += atts
        q = {**quote.normalized, "version": quote.version, "supersedes_version": quote.version - 1 or None}
        alert(at, f"New reply received from {v.name}" + (f" with {len(atts)} attachment(s)" if atts else ""), "success", "reply_received")
        audit(at, "reply_captured", "vendor", {"from": r.from_addr, "match_method": "thread",
                                               "attachments": [a.filename for a in atts]})
        message, level = quote_alert(q)
        alert(at + timedelta(seconds=6), message, level, "quote_parsed")
        audit(at + timedelta(seconds=6), "quote_parsed", "system", {"quote": q})

    # The over-budget, late quote waits for the visitor, with a drafted reply.
    held = quotes["hoysala-compute"]
    issues = quote_issues(held.normalized, SPEC)
    reasons = [i[0] for i in issues]
    followup = FollowUp(
        id=str(uuid.uuid4()), rfq_id=rfq_id, vendor_id=held.vendor_id, quote_id=held.id, reasons=reasons,
        draft_subject=f"Re: [{rfq_id}] Request for Quotation: {SPEC['quantity']} x {SPEC['item']}", draft_body=FOLLOW_UP_BODY,
        created_at=held.created_at)
    alert(held.created_at + timedelta(seconds=2), f"Exception: {held.normalized['vendor_name']} — {reasons[0]}"
          + (f" (+{len(reasons) - 1} more)" if len(reasons) > 1 else ""), "critical", "quote_exception")
    alerts[-1].read = False

    async with session_scope() as s:
        # Flushed in dependency order: the models have foreign keys but few ORM relationships.
        for group in ([RFQ(id=rfq_id, user_id=user, raw_prompt=PROMPT, sandbox_redirect_email=DEMO_EMAIL, rfq_spec=SPEC,
                           status="EXCEPTION_REVIEW", created_at=start)],
                      list(vendors.values()), [*threads, *inbound, *alerts, *audits], [*files, *history], [followup]):
            s.add_all(group)
            await s.flush()

    state = {
        "rfq_id": rfq_id, "user_id": user, "raw_prompt": PROMPT, "sandbox_redirect_email": DEMO_EMAIL, "rfq_spec": SPEC,
        "approved_vendor_ids": [t.vendor_id for t in threads], "status": "EXCEPTION_REVIEW",
        "evaluated_quote_ids": [q.id for q in history],
        "exception_queue": [{
            "exception_id": str(uuid.uuid4()), "vendor_id": held.vendor_id, "vendor_name": held.normalized["vendor_name"],
            "quote_id": held.id, "reasons": reasons, "severity": "critical", "followup_id": followup.id,
            "followup_subject": followup.draft_subject, "followup_body": followup.draft_body}],
    }
    graph, config = runner.get_graph(), runner.config_for(rfq_id)
    await graph.aupdate_state(config, state, as_node="evaluate_quotes")
    await graph.ainvoke(None, config)  # runs into Checkpoint 2 and stops there
    return rfq_id


def _seed_reply(r: DemoReply, rfq_id: str, user: str, at: datetime, vendor: Vendor,
                latest: Optional[Quote]) -> tuple[Quote, InboundMessage, list[Attachment]]:
    """One stored reply and its quote, built with the live parser and cost calculator."""
    mail = r.message(rfq_id, at)
    payload = extract_payload(mail.body_text, mail.body_html, [(a.filename, a.mime_type, a.data) for a in mail.attachments])
    text = payload.render()
    quote = finalize_quote(
        QuoteExtraction(**r.extraction), vendor_id=vendor.id, vendor_name=vendor.name, source_format=payload.source_format,
        spec=SPEC, previous=latest.normalized if latest else None, source_text=text, quoted_on=at.date())
    msg = InboundMessage(
        id=str(uuid.uuid4()), rfq_id=rfq_id, vendor_id=vendor.id, mailbox=user, gmail_message_id=mail.id,
        gmail_thread_id=mail.thread_id, rfc822_message_id=mail.rfc822_message_id, match_method="thread", kind="reply",
        from_addr=mail.from_addr, subject=mail.subject, received_at=at, body_text=mail.body_text, body_html=mail.body_html,
        attachments_meta=payload.attachment_meta, detected_format=payload.source_format, extracted_text=text,
        processed=True, created_at=at)
    if latest is not None:
        latest.is_latest = False
    row = Quote(
        id=str(uuid.uuid4()), rfq_id=rfq_id, vendor_id=vendor.id, vendor_key=vendor.id, inbound_message_id=msg.id,
        version=latest.version + 1 if latest else 1, is_latest=True, normalized=quote.model_dump(),
        source_format=payload.source_format, quote_status=quote.quote_status, total_landed_cost=quote.total_landed_cost,
        confidence=quote.confidence_score, created_at=at + timedelta(seconds=6))
    files = [Attachment(inbound_message_id=msg.id, filename=a.filename, mime_type=a.mime_type, size=a.size, data=a.data)
             for a in mail.attachments]
    return row, msg, files


# ---------------------------------------------------------------------------
# Simulated replies
# ---------------------------------------------------------------------------
def next_reply(played: set[str], waiting_on: set[str]) -> Optional[DemoReply]:
    """The next reply to play. A vendor the visitor has just written to answers first."""
    ready = [r for r in SIMULATED if r.key not in played and (r.after is None or r.after in played)]
    return next((r for r in ready if r.vendor in waiting_on), ready[0] if ready else None)


async def simulate_reply(user: str) -> dict:
    """Deliver one vendor reply through the live path: matching, storing, parsing, costing and evaluation."""
    async with session_scope() as s:
        rfq_id = await _rfq_id(s, user)
        if rfq_id is None:
            raise DemoExhausted
        if runner.is_busy(rfq_id):
            raise runner.RFQBusy(rfq_id)
        received = (await s.execute(
            select(InboundMessage.gmail_message_id, InboundMessage.vendor_id, InboundMessage.created_at, InboundMessage.processed)
            .where(InboundMessage.rfq_id == rfq_id))).all()
        sent = (await s.execute(
            select(Vendor.domain, FollowUp.vendor_id, FollowUp.sent_at).join(Vendor, Vendor.id == FollowUp.vendor_id)
            .where(FollowUp.rfq_id == rfq_id, FollowUp.status == "SENT"))).all()
    played = {reply_key(m.gmail_message_id, rfq_id) for m in received}
    waiting_on = {f.domain.removesuffix(".example") for f in sent
                  if not any(m.vendor_id == f.vendor_id and m.created_at > f.sent_at for m in received)}

    # A reply stored by a click that was interrupted is finished before a new one is played.
    if all(m.processed for m in received):
        reply = next_reply(played, waiting_on)
        if reply is None:
            raise DemoExhausted
        played.add(reply.key)
        await gmail_listener.store_reply(
            user, reply.message(rfq_id, datetime.now(timezone.utc)), await gmail_listener.load_outbound_refs(user))
        caption, sender = reply.caption, reply.from_addr
    else:
        caption, sender = "Finished reading a reply that was interrupted.", ""
    await runner.run_replies(rfq_id)
    if await unprocessed_inbound_ids(rfq_id):
        raise runner.RFQBusy(rfq_id)
    return {"rfq_id": rfq_id, "from": sender, "caption": caption,
            "remaining": sum(r.key not in played for r in SIMULATED)}
