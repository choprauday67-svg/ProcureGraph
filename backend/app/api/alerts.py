"""Alert feed: SSE stream + polling fallback."""
from __future__ import annotations

import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.deps import current_user
from app.db.models import RFQ, Alert
from app.db.session import get_session, session_scope
from app.services import alert_service

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@router.get("")
async def list_alerts(
    rfq_id: Optional[str] = None,
    limit: int = 50,
    s: AsyncSession = Depends(get_session),
    user: str = Depends(current_user),
):
    q = select(Alert).where(Alert.user_email == user).order_by(Alert.created_at.desc()).limit(min(limit, 200))
    if rfq_id:
        q = q.where(Alert.rfq_id == rfq_id)
    rows = (await s.execute(q)).scalars().all()
    return [alert_service.alert_to_dict(a) for a in rows]


@router.get("/stream")
async def stream(request: Request, user: str = Depends(current_user)):
    queue = alert_service.subscribe()
    owners: dict[str, Optional[str]] = {}  # rfq_id -> owner, cached per connection

    async def visible(evt: dict) -> bool:
        if evt.get("user") is not None:
            return evt["user"] == user
        rfq_id = (evt.get("data") or {}).get("rfq_id")
        if not rfq_id:
            return False
        if rfq_id not in owners:
            async with session_scope() as s:
                owners[rfq_id] = (await s.execute(select(RFQ.user_id).where(RFQ.id == rfq_id))).scalar_one_or_none()
        return owners[rfq_id] == user

    async def gen():
        try:
            yield {"event": "ready", "data": "{}"}
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": "{}"}
                    continue
                if await visible(evt):
                    yield {"event": evt["type"], "data": json.dumps(evt["data"])}
        finally:
            alert_service.unsubscribe(queue)

    return EventSourceResponse(gen())


@router.post("/{alert_id}/read")
async def mark_read(alert_id: str, s: AsyncSession = Depends(get_session), user: str = Depends(current_user)):
    await s.execute(update(Alert).where(Alert.id == alert_id, Alert.user_email == user).values(read=True))
    return {"ok": True}


@router.post("/read-all")
async def mark_all_read(s: AsyncSession = Depends(get_session), user: str = Depends(current_user)):
    await s.execute(update(Alert).where(Alert.read.is_(False), Alert.user_email == user).values(read=True))
    return {"ok": True}
