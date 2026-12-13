"""Background Gmail poller: captures vendor replies to tracked RFQ threads and wakes the graph."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import tldextract
from sqlalchemy import select

from app.agent import runner
from app.config import get_settings
from app.db.models import RFQ, Attachment, FollowUp, InboundMessage, SentThread, Vendor
from app.db.session import session_scope
from app.services import alert_service, gmail_service

log = logging.getLogger(__name__)

TAG_RE = re.compile(r"\[(PG-\d{4}-[0-9A-F]{4})\]", re.I)
ACTIVE_STATUSES = ("AWAITING_QUOTES", "EXCEPTION_REVIEW", "SENDING")
_extract = tldextract.TLDExtract(suffix_list_urls=())

_status: dict = {"running": False, "last_poll": None, "last_error": None, "messages_captured": 0}


def listener_status() -> dict:
    return dict(_status)


def _reg_domain(email: str) -> str:
    host = email.split("@")[-1]
    e = _extract(host)
    return f"{e.domain}.{e.suffix}".lower() if e.suffix else host.lower()


async def _match(msg: gmail_service.FullMessage, me: str) -> Optional[tuple[str, Optional[str]]]:
    """Return (rfq_id, vendor_id) if this message is a vendor reply to one of *this mailbox owner's* RFQs."""
    async with session_scope() as s:
        thread = (
            await s.execute(
                select(SentThread)
                .join(RFQ, RFQ.id == SentThread.rfq_id)
                .where(SentThread.gmail_thread_id == msg.thread_id, RFQ.user_id == me)
            )
        ).scalars().first()
        if thread is not None:
            # In sandbox mode several vendors share one inbox, so thread id is the reliable key.
            return thread.rfq_id, thread.vendor_id

        m = TAG_RE.search(msg.subject or "")
        if not m:
            return None
        rfq_id = m.group(1).upper()
        rfq = await s.get(RFQ, rfq_id)
        if rfq is None or rfq.user_id != me:
            return None  # a tag from someone else's RFQ never reaches this user's run
        # Fallback: match the sender domain to an approved vendor of that RFQ.
        dom = _reg_domain(msg.from_email)
        vendor = (
            await s.execute(select(Vendor).where(Vendor.rfq_id == rfq_id, Vendor.domain == dom))
        ).scalars().first()
        return rfq_id, vendor.id if vendor else None


async def _capture(message_id: str, me: str) -> Optional[str]:
    async with session_scope() as s:
        exists = (
            await s.execute(select(InboundMessage.id).where(InboundMessage.gmail_message_id == message_id))
        ).first()
        if exists:
            return None
        own = (
            await s.execute(select(SentThread.id).where(SentThread.gmail_message_id == message_id))
        ).first() or (
            await s.execute(select(FollowUp.id).where(FollowUp.gmail_message_id == message_id))
        ).first()
        if own:
            return None

    msg = await gmail_service.get_message_full(me, message_id)
    if msg.is_own_outbound or "DRAFT" in msg.label_ids:
        return None  # our own outbound mail (RFQs, follow-ups), tagged with a custom header
    matched = await _match(msg, me)
    if matched is None:
        return None
    rfq_id, vendor_id = matched

    async with session_scope() as s:
        inbound = InboundMessage(
            rfq_id=rfq_id, vendor_id=vendor_id, gmail_message_id=msg.id, gmail_thread_id=msg.thread_id,
            from_addr=msg.from_addr, subject=msg.subject, received_at=msg.date,
            body_text=msg.body_text, body_html=msg.body_html,
            attachments_meta=[{"filename": a.filename, "mime_type": a.mime_type, "size": a.size} for a in msg.attachments],
        )
        s.add(inbound)
        await s.flush()
        for a in msg.attachments:
            s.add(Attachment(inbound_message_id=inbound.id, filename=a.filename, mime_type=a.mime_type, size=a.size, data=a.data))
        vendor = await s.get(Vendor, vendor_id) if vendor_id else None
        vendor_name = vendor.name if vendor else msg.from_addr
        inbound_id = inbound.id

    _status["messages_captured"] += 1
    att = f" with {len(msg.attachments)} attachment(s)" if msg.attachments else ""
    await alert_service.emit(
        f"New quote received from {vendor_name}{att}",
        rfq_id=rfq_id, level="success", kind="reply_received",
        payload={"inbound_id": inbound_id, "from": msg.from_addr, "subject": msg.subject},
    )
    await alert_service.audit(
        "reply_captured", rfq_id=rfq_id, actor="vendor",
        data={"gmail_message_id": msg.id, "from": msg.from_addr, "subject": msg.subject,
              "attachments": [a.filename for a in msg.attachments]},
    )
    await gmail_service.mark_processed(me, msg.id)
    return rfq_id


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
    ids, new_cursor = await gmail_service.list_new_message_ids(me, cursor)
    touched: set[str] = set()
    for mid in ids:
        try:
            rfq_id = await _capture(mid, me)
            if rfq_id:
                touched.add(rfq_id)
        except Exception as exc:
            log.warning("Failed to capture message %s: %s", mid, exc)
    if new_cursor:
        await gmail_service.save_history_cursor(me, new_cursor)

    # Wake every active RFQ that has unprocessed replies (covers replies that arrived mid-step).
    async with session_scope() as s:
        rows = await s.execute(
            select(InboundMessage.rfq_id)
            .join(RFQ, RFQ.id == InboundMessage.rfq_id)
            .where(InboundMessage.processed.is_(False), RFQ.status.in_(ACTIVE_STATUSES), RFQ.user_id == me)
            .distinct()
        )
        touched |= set(rows.scalars())
    for rfq_id in touched:
        try:
            await runner.wake_if_waiting(rfq_id)
        except Exception as exc:
            log.warning("Could not wake %s: %s", rfq_id, exc)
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
