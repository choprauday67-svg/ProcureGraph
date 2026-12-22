"""Background Gmail poller: captures vendor replies to tracked RFQ threads and wakes the graph."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from googleapiclient.errors import HttpError
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.agent import runner
from app.config import get_settings
from app.db.models import RFQ, Attachment, CaptureFailure, FollowUp, InboundMessage, SentThread, Vendor
from app.db.session import session_scope
from app.services import alert_service, gmail_service
from app.services.reply_matching import OutboundRef, classify, match_reply, message_ids

log = logging.getLogger(__name__)

ACTIVE_STATUSES = ("AWAITING_QUOTES", "EXCEPTION_REVIEW", "SENDING")
LISTENING_STATUSES = (*ACTIVE_STATUSES, "COMPLETED")  # a revised quote can arrive after closing
MAX_CAPTURE_ATTEMPTS = 12  # with the backoff below, about 5 hours
SEARCH_DAYS = 60

_status: dict = {"running": False, "last_poll": None, "last_error": None, "messages_captured": 0}


def listener_status() -> dict:
    return dict(_status)


async def load_outbound_refs(me: str) -> list[OutboundRef]:
    """Everything this mailbox owner has sent to vendors. Limiting it to their RFQs keeps users isolated."""
    async with session_scope() as s:
        rows = (await s.execute(
            select(SentThread, Vendor, RFQ.sandbox_redirect_email)
            .join(RFQ, RFQ.id == SentThread.rfq_id).join(Vendor, Vendor.id == SentThread.vendor_id)
            .where(RFQ.user_id == me)
        )).all()
        followups = (await s.execute(
            select(FollowUp.rfq_id, FollowUp.vendor_id, FollowUp.rfc822_message_id)
            .join(RFQ, RFQ.id == FollowUp.rfq_id)
            .where(RFQ.user_id == me, FollowUp.rfc822_message_id.is_not(None))
        )).all()
        replies = (await s.execute(
            select(InboundMessage.rfq_id, InboundMessage.vendor_id, InboundMessage.rfc822_message_id)
            .where(InboundMessage.mailbox == me, InboundMessage.vendor_id.is_not(None),
                   InboundMessage.rfc822_message_id.is_not(None))
        )).all()
    refs = {
        (t.rfq_id, t.vendor_id): OutboundRef(
            rfq_id=t.rfq_id, vendor_id=t.vendor_id, gmail_thread_id=t.gmail_thread_id,
            message_ids=set(message_ids(t.rfc822_message_id)), vendor_domain=v.domain or "",
            contact_email=v.contact_email or "", sandbox=bool(sandbox),
        )
        for t, v, sandbox in rows
    }
    for rfq_id, vendor_id, mid in [*followups, *replies]:
        if (rfq_id, vendor_id) in refs:
            refs[(rfq_id, vendor_id)].message_ids.update(message_ids(mid))
    return list(refs.values())


async def _capture(message_id: str, me: str, refs: list[OutboundRef]) -> Optional[str]:
    """Store one Gmail message if it is a reply to a tracked RFQ. Safe to call twice, from two processes."""
    async with session_scope() as s:
        seen = select(InboundMessage.id).where(
            InboundMessage.mailbox == me, InboundMessage.gmail_message_id == message_id)
        if (await s.execute(seen)).first():
            return None

    try:
        msg = await gmail_service.get_message_full(me, message_id)
    except HttpError as exc:
        if exc.resp is not None and exc.resp.status == 404:
            return None  # deleted before we got to it
        raise
    rfq_id = await store_reply(me, msg, refs)
    if rfq_id is not None:
        _status["messages_captured"] += 1
        await gmail_service.mark_processed(me, msg.id)
    return rfq_id


async def store_reply(me: str, msg: gmail_service.FullMessage, refs: list[OutboundRef]) -> Optional[str]:
    """Match a message to an RFQ, store it once and announce it. Returns the RFQ id, or None if nothing was stored."""
    if msg.is_own_outbound or "DRAFT" in msg.label_ids:
        return None  # our own outbound mail (RFQs, follow-ups), tagged with a custom header
    match = match_reply(msg, refs, me)
    if match is None:
        return None
    rfq_id, vendor_id = match.rfq_id, match.vendor_id
    kind = classify(from_email=msg.from_email, auto_submitted=msg.auto_submitted, content_type=msg.content_type,
                    has_attachments=bool(msg.attachments))

    async with session_scope() as s:
        # The unique constraint decides who wins if two polls overlap; the loser inserts nothing.
        inbound_id = (await s.execute(
            insert(InboundMessage)
            .values(
                rfq_id=rfq_id, vendor_id=vendor_id, mailbox=me, gmail_message_id=msg.id, gmail_thread_id=msg.thread_id,
                rfc822_message_id=msg.rfc822_message_id or None, match_method=match.method, kind=kind,
                processed=kind != "reply",
                from_addr=msg.from_addr, subject=msg.subject, received_at=msg.date,
                body_text=msg.body_text, body_html=msg.body_html,
                attachments_meta=[{"filename": a.filename, "mime_type": a.mime_type, "size": a.size} for a in msg.attachments],
            )
            .on_conflict_do_nothing(constraint="uq_inbound_mailbox_message")
            .returning(InboundMessage.id)
        )).scalar_one_or_none()
        if inbound_id is None:
            return None
        for a in msg.attachments:
            s.add(Attachment(inbound_message_id=inbound_id, filename=a.filename, mime_type=a.mime_type, size=a.size, data=a.data))
        vendor = await s.get(Vendor, vendor_id) if vendor_id else None
        vendor_name = vendor.name if vendor else msg.from_addr

    payload = {"inbound_id": inbound_id, "from": msg.from_addr, "subject": msg.subject}
    if kind == "bounce":
        await alert_service.emit(f"The email to {vendor_name} could not be delivered. Check their address.",
                                 rfq_id=rfq_id, level="critical", kind="rfq_bounced", payload=payload)
    elif kind == "auto_reply":
        await alert_service.emit(f"Automatic reply from {vendor_name}; still waiting for their quote",
                                 rfq_id=rfq_id, level="info", kind="auto_reply", payload=payload)
    else:
        att = f" with {len(msg.attachments)} attachment(s)" if msg.attachments else ""
        await alert_service.emit(f"New reply received from {vendor_name}{att}",
                                 rfq_id=rfq_id, level="success", kind="reply_received", payload=payload)
    await alert_service.audit(
        "reply_captured", rfq_id=rfq_id, actor="vendor",
        data={"gmail_message_id": msg.id, "from": msg.from_addr, "subject": msg.subject, "kind": kind,
              "match_method": match.method, "attachments": [a.filename for a in msg.attachments]},
    )
    return rfq_id


# ---------------------------------------------------------------------------
# Failed captures: the mailbox cursor moves on, so a message that failed has to be remembered
# ---------------------------------------------------------------------------
def _retry_due(f: CaptureFailure, now: datetime) -> bool:
    wait = timedelta(seconds=min(30 * f.attempts**2, 3600))
    return f.attempts < MAX_CAPTURE_ATTEMPTS and f.updated_at <= now - wait


async def _due_failures(me: str) -> list[str]:
    async with session_scope() as s:
        rows = (await s.execute(select(CaptureFailure).where(CaptureFailure.mailbox == me))).scalars().all()
    now = datetime.now(timezone.utc)
    return [f.gmail_message_id for f in rows if _retry_due(f, now)]


async def _record_failure(me: str, message_id: str, error: str) -> None:
    async with session_scope() as s:
        attempts = (await s.execute(
            insert(CaptureFailure).values(mailbox=me, gmail_message_id=message_id, attempts=1, last_error=error[:1000])
            .on_conflict_do_update(
                index_elements=[CaptureFailure.mailbox, CaptureFailure.gmail_message_id],
                set_={"attempts": CaptureFailure.attempts + 1, "last_error": error[:1000], "updated_at": func.now()},
            )
            .returning(CaptureFailure.attempts)
        )).scalar_one()
    if attempts == MAX_CAPTURE_ATTEMPTS:
        await alert_service.emit(
            "An email in your inbox could not be read after several tries. Check Gmail for a vendor reply that isn't shown here.",
            level="critical", kind="capture_failed", user_email=me, payload={"gmail_message_id": message_id})


async def _clear_failure(me: str, message_id: str) -> None:
    async with session_scope() as s:
        await s.execute(delete(CaptureFailure).where(
            CaptureFailure.mailbox == me, CaptureFailure.gmail_message_id == message_id))


async def poll_once() -> int:
    """Poll every connected mailbox. One user's failure (revoked token, quota) never blocks the others."""
    total = 0
    for me in await gmail_service.connected_users():
        try:
            total += await poll_mailbox(me)
        except gmail_service.GmailNotConnected:
            continue
        except Exception as exc:
            log.warning("Gmail poll failed for one mailbox: %s", exc)
            _status["last_error"] = str(exc)[:500]
    return total


async def poll_mailbox(me: str) -> int:
    cursor = await gmail_service.get_history_cursor(me)
    async with session_scope() as s:
        since = datetime.now(timezone.utc) - timedelta(days=SEARCH_DAYS)
        rfq_ids = list((await s.execute(
            select(RFQ.id).where(RFQ.user_id == me, RFQ.created_at >= since, RFQ.status.in_(LISTENING_STATUSES))
        )).scalars())
    new_ids, new_cursor = await gmail_service.list_new_message_ids(me, cursor, rfq_ids)
    retries = await _due_failures(me)
    ids = list(dict.fromkeys([*retries, *new_ids]))
    refs = await load_outbound_refs(me) if ids else []
    for mid in ids:
        try:
            await _capture(mid, me, refs)
        except Exception as exc:
            log.warning("Failed to capture message %s, will retry: %s", mid, exc)
            await _record_failure(me, mid, str(exc))
        else:
            if mid in retries:
                await _clear_failure(me, mid)
    # Only after every failure is on record: if that write failed we raised, and the next poll starts here again.
    if new_cursor:
        await gmail_service.save_history_cursor(me, new_cursor)

    # Hand over every RFQ with unprocessed replies (also covers replies that arrived mid-step).
    async with session_scope() as s:
        rows = await s.execute(
            select(InboundMessage.rfq_id)
            .join(RFQ, RFQ.id == InboundMessage.rfq_id)
            .where(InboundMessage.processed.is_(False), RFQ.status.in_(LISTENING_STATUSES), RFQ.user_id == me)
            .distinct()
        )
        waiting = list(rows.scalars())
    for rfq_id in waiting:
        runner.process_replies(rfq_id)
    return len(ids)


async def run_forever(stop: asyncio.Event) -> None:
    interval = max(10, get_settings().gmail_poll_seconds)
    backoff = interval
    _status["running"] = True
    log.info("Gmail listener started (every %ss)", interval)
    while not stop.is_set():
        try:
            await poll_once()
            _status["last_poll"] = datetime.now(timezone.utc).isoformat()
            _status["last_error"] = None
            backoff = interval
        except Exception as exc:
            log.exception("Gmail poll failed")
            _status["last_error"] = str(exc)[:500]
            backoff = min(backoff * 2, 600)
        try:
            await asyncio.wait_for(stop.wait(), timeout=backoff)
        except asyncio.TimeoutError:
            pass
    _status["running"] = False
