"""Real-time UI alerts: persisted to Postgres and fanned out to SSE subscribers in-process."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal, Optional

from app.db.models import RFQ, Alert, AuditEvent
from app.db.session import session_scope

log = logging.getLogger(__name__)

Level = Literal["info", "success", "warning", "critical"]

_subscribers: set[asyncio.Queue] = set()


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=200)
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    _subscribers.discard(q)


def _publish(event: dict[str, Any]) -> None:
    """Fan out to every open stream; each stream drops events that aren't its user's (see api/alerts.py)."""
    for q in list(_subscribers):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            log.debug("Dropping alert for slow SSE subscriber")


def alert_to_dict(a: Alert) -> dict[str, Any]:
    return {
        "id": a.id,
        "rfq_id": a.rfq_id,
        "level": a.level,
        "kind": a.kind,
        "message": a.message,
        "payload": a.payload or {},
        "read": a.read,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


async def emit(
    message: str,
    *,
    rfq_id: Optional[str] = None,
    level: Level = "info",
    kind: str = "info",
    payload: Optional[dict[str, Any]] = None,
    user_email: Optional[str] = None,
) -> dict[str, Any]:
    async with session_scope() as s:
        if user_email is None and rfq_id:
            rfq = await s.get(RFQ, rfq_id)
            user_email = rfq.user_id if rfq else None
        a = Alert(rfq_id=rfq_id, user_email=user_email, level=level, kind=kind, message=message, payload=payload or {})
        s.add(a)
        await s.flush()
        await s.refresh(a)
        data = alert_to_dict(a)
    _publish({"type": "alert", "data": data, "user": user_email})
    return data


def notify_rfq_changed(rfq_id: str, status: Optional[str] = None) -> None:
    """Lightweight non-persisted event so dashboards refetch."""
    _publish({"type": "rfq", "data": {"rfq_id": rfq_id, "status": status}, "user": None})


async def audit(event: str, *, rfq_id: Optional[str], actor: str = "system", data: Optional[dict] = None) -> None:
    async with session_scope() as s:
        s.add(AuditEvent(rfq_id=rfq_id, actor=actor, event=event, data=data or {}))
