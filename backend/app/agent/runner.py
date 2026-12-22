"""Runs and resumes graph threads in the background, one at a time per RFQ."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from langgraph.types import Command
from sqlalchemy import select

from app import demo
from app.agent.common import set_status
from app.agent.graph import compile_graph, unprocessed_inbound_ids
from app.agent.late_replies import ingest_outside_graph
from app.agent.run_lock import RFQBusy, exclusive, is_locked
from app.db.models import RFQ
from app.db.session import get_checkpointer, session_scope
from app.services import alert_service

log = logging.getLogger(__name__)

_graph = None
_tasks: set[asyncio.Task] = set()


def get_graph():
    global _graph
    if _graph is None:
        _graph = compile_graph(get_checkpointer())
    return _graph


def config_for(rfq_id: str) -> dict:
    return {"configurable": {"thread_id": rfq_id}, "recursion_limit": 100}


async def _mark_demo(rfq_id: str) -> None:
    """Runs can start outside a request (startup recovery), so the demo guard is set from the RFQ's owner."""
    async with session_scope() as s:
        demo.enter((await s.execute(select(RFQ.user_id).where(RFQ.id == rfq_id))).scalar_one_or_none())


async def _drive(rfq_id: str, payload: Any, expect: Optional[str] = None) -> None:
    """Run the graph. With `expect`, do nothing unless it is still paused at that node.

    The check happens while holding the RFQ, so a duplicate click or an overlapping poll can't push its
    resume value into whichever checkpoint the thread has reached since.
    """
    try:
        await _mark_demo(rfq_id)
        async with exclusive(rfq_id):
            if expect is not None and (at := await paused_at(rfq_id)) != expect:
                log.info("Skipped a stale resume of %s: expected %s, now at %s", rfq_id, expect, at)
                return
            await get_graph().ainvoke(payload, config_for(rfq_id))
    except Exception as exc:
        log.exception("Graph run failed for %s", rfq_id)
        await set_status(rfq_id, "FAILED", error=str(exc)[:2000])
        await alert_service.emit(
            f"The run stopped. {exc}", rfq_id=rfq_id, level="critical", kind="pipeline_error"
        )


def _spawn(coro) -> asyncio.Task:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


def start(rfq_id: str, initial_state: dict) -> asyncio.Task:
    return _spawn(_drive(rfq_id, initial_state))


def resume_after_vendor_approval(rfq_id: str) -> asyncio.Task:
    """Checkpoint 1 uses interrupt_before, so continuing is invoke(None)."""
    return _spawn(_drive(rfq_id, None, expect="draft_and_send_rfqs"))


def resume_after_review(rfq_id: str, decisions: list[dict]) -> asyncio.Task:
    """Checkpoint 2."""
    return _spawn(_drive(rfq_id, Command(resume={"decisions": decisions}), expect="exception_review"))


def initial_state(rfq: RFQ) -> dict:
    return {
        "rfq_id": rfq.id, "user_id": rfq.user_id, "raw_prompt": rfq.raw_prompt,
        "sandbox_redirect_email": rfq.sandbox_redirect_email, "rfq_spec": {}, "discovered_vendors": [],
        "approved_vendor_ids": [], "email_drafts": {}, "sent_threads": {}, "inbound_replies": [],
        "normalized_quotes": [], "alerts": [], "exception_queue": [], "status": "INTAKE",
        "pending_inbound_ids": [], "approved_followups": [], "evaluated_quote_ids": [],
    }


# What the request is doing while the step it failed at runs again. Later steps all handle replies.
_RETRY_STATUS = {"parse_requirements": "INTAKE", "discover_vendors": "DISCOVERING", "draft_and_send_rfqs": "SENDING",
                 "exception_review": "EXCEPTION_REVIEW"}


async def retry_failed(rfq_id: str) -> bool:
    """Continue a failed run from the step that failed. False if it isn't failed (any more).

    Every step is safe to repeat. A run only fails at the sending step after the buyer approved it, and each vendor's
    email is claimed once, so nothing is sent twice or without approval.
    """
    async with exclusive(rfq_id, wait_seconds=0):
        async with session_scope() as s:
            rfq = await s.get(RFQ, rfq_id)
            if rfq is None or rfq.status != "FAILED":
                return False
            at = await paused_at(rfq_id)
            fresh = at is None or at == "__start__"
            rfq.status, rfq.error = "INTAKE" if fresh else _RETRY_STATUS.get(at, "AWAITING_QUOTES"), None
            state = initial_state(rfq)
    _spawn(_drive(rfq_id, state) if fresh else _drive(rfq_id, None, expect=at))
    return True


async def snapshot(rfq_id: str):
    return await get_graph().aget_state(config_for(rfq_id))


async def paused_at(rfq_id: str) -> Optional[str]:
    """Name of the node the thread is paused before/in, or None if idle/finished."""
    snap = await snapshot(rfq_id)
    if not snap or not snap.next:
        return None
    return snap.next[0]


async def update_state(rfq_id: str, values: dict, *, expect: str) -> None:
    """Write to a paused thread. Raises RFQBusy if it is running or no longer paused at `expect`."""
    async with exclusive(rfq_id, wait_seconds=10):
        if await paused_at(rfq_id) != expect:
            raise RFQBusy(rfq_id)
        await get_graph().aupdate_state(config_for(rfq_id), values)


def is_busy(rfq_id: str) -> bool:
    return is_locked(rfq_id)


# Nodes a crash or restart can leave a thread stopped at. All of them are safe to run again.
REPLY_NODES = {"polymorphic_quote_parser", "evaluate_quotes", "send_followups", "finalize"}


async def run_replies(rfq_id: str) -> None:
    """Handle every unprocessed reply of this RFQ, wherever its graph is paused."""
    try:
        await _mark_demo(rfq_id)
        async with exclusive(rfq_id, wait_seconds=0):
            ids = await unprocessed_inbound_ids(rfq_id)
            async with session_scope() as s:
                rfq = await s.get(RFQ, rfq_id)
                closed = rfq is None or rfq.status == "COMPLETED"
            if not ids or rfq is None:
                return
            at = await paused_at(rfq_id)
            if closed or at == "exception_review":
                await ingest_outside_graph(rfq_id, ids)
                return
        if at == "await_quotes":
            await _drive(rfq_id, Command(resume={"wake": "new_reply"}), expect="await_quotes")
        elif at in REPLY_NODES:
            await _drive(rfq_id, None, expect=at)
    except RFQBusy:
        pass  # the replies stay unprocessed in the database, so the next poll tries again
    except Exception:
        log.exception("Could not process replies for %s", rfq_id)


def process_replies(rfq_id: str) -> Optional[asyncio.Task]:
    """Called by the Gmail listener for every RFQ that has unprocessed replies."""
    return None if is_busy(rfq_id) else _spawn(run_replies(rfq_id))


async def recover_interrupted_runs() -> int:
    """At startup: continue runs that a crash or restart stopped while handling replies."""
    async with session_scope() as s:
        rows = await s.execute(
            select(RFQ.id, RFQ.status).where(
                RFQ.status.in_(("SENDING", "AWAITING_QUOTES", "EXCEPTION_REVIEW")),
                RFQ.user_id.not_like(demo.DEMO_LIKE))  # a visitor can reset instead; don't slow startup for them
        )
        candidates = rows.all()
    resumed = 0
    for rfq_id, status in candidates:
        try:
            at = await paused_at(rfq_id)
        except Exception as exc:
            log.warning("Could not read the state of %s: %s", rfq_id, exc)
            continue
        # SENDING is only set after the buyer approved, and each vendor's send is claimed once, so that is safe too.
        if at in REPLY_NODES or (status == "SENDING" and at == "draft_and_send_rfqs"):
            log.info("Resuming %s, interrupted at %s", rfq_id, at)
            _spawn(_drive(rfq_id, None, expect=at))
            resumed += 1
    return resumed


async def shutdown() -> None:
    for t in list(_tasks):
        t.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
