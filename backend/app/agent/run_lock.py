"""One graph run per RFQ at a time, across tasks and across processes.

An asyncio lock covers this process. A lease row covers other ones: hosts overlap the old and new
instance during a deploy, and both poll Gmail. A lease is used instead of holding SELECT ... FOR UPDATE
for the whole run because a run takes minutes of LLM calls and its own nodes update the RFQ row, and
instead of a session advisory lock because Neon's pooler (PgBouncer) doesn't keep sessions.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import AsyncIterator, Optional

from sqlalchemy import delete, func, update
from sqlalchemy.dialects.postgresql import insert

from app.db.models import RunLease
from app.db.session import session_scope

log = logging.getLogger(__name__)

LEASE_SECONDS = 60
HEARTBEAT_SECONDS = 15
RETRY_SECONDS = 1.0

_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class RFQBusy(RuntimeError):
    """Another run holds this RFQ."""


def is_locked(rfq_id: str) -> bool:
    return _locks[rfq_id].locked()


def _expiry():
    return func.now() + timedelta(seconds=LEASE_SECONDS)


async def _try_acquire(rfq_id: str, token: str) -> bool:
    """Atomic: Postgres row-locks the conflicting row, so only one caller can take an expired lease."""
    stmt = (
        insert(RunLease)
        .values(rfq_id=rfq_id, token=token, expires_at=_expiry())
        .on_conflict_do_update(
            index_elements=[RunLease.rfq_id],
            set_={"token": token, "expires_at": _expiry()},
            where=RunLease.expires_at < func.now(),
        )
        .returning(RunLease.token)
    )
    async with session_scope() as s:
        return (await s.execute(stmt)).first() is not None


async def _heartbeat(rfq_id: str, token: str, owner: asyncio.Task) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            async with session_scope() as s:
                held = (await s.execute(
                    update(RunLease).where(RunLease.rfq_id == rfq_id, RunLease.token == token)
                    .values(expires_at=_expiry())
                )).rowcount
        except Exception as exc:  # a brief DB blip: the lease outlives a few missed beats
            log.warning("Could not renew the run lease for %s: %s", rfq_id, exc)
            continue
        if not held:
            log.error("Lost the run lease for %s to another process; stopping this run", rfq_id)
            owner.cancel()
            return


@asynccontextmanager
async def exclusive(rfq_id: str, *, wait_seconds: Optional[float] = None) -> AsyncIterator[None]:
    """Hold the RFQ. `wait_seconds=0` gives up at once with RFQBusy; None waits as long as it takes."""
    if wait_seconds == 0 and is_locked(rfq_id):
        raise RFQBusy(rfq_id)
    loop = asyncio.get_running_loop()
    deadline = None if wait_seconds is None else loop.time() + wait_seconds
    try:
        await asyncio.wait_for(_locks[rfq_id].acquire(), timeout=wait_seconds or None)
    except asyncio.TimeoutError:
        raise RFQBusy(rfq_id) from None
    try:
        token = str(uuid.uuid4())
        while not await _try_acquire(rfq_id, token):
            if deadline is not None and loop.time() >= deadline:
                raise RFQBusy(rfq_id)
            await asyncio.sleep(RETRY_SECONDS)
        beat = asyncio.create_task(_heartbeat(rfq_id, token, asyncio.current_task()))  # type: ignore[arg-type]
        try:
            yield
        finally:
            beat.cancel()
            async with session_scope() as s:
                await s.execute(delete(RunLease).where(RunLease.rfq_id == rfq_id, RunLease.token == token))
    finally:
        _locks[rfq_id].release()
