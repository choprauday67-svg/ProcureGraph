"""Runs and resumes graph threads in the background, one at a time per RFQ."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Optional

from langgraph.types import Command

from app.agent.common import set_status
from app.agent.graph import compile_graph
from app.db.session import get_checkpointer
from app.services import alert_service

log = logging.getLogger(__name__)

_graph = None
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_tasks: set[asyncio.Task] = set()


def get_graph():
    global _graph
    if _graph is None:
        _graph = compile_graph(get_checkpointer())
    return _graph


def config_for(rfq_id: str) -> dict:
    return {"configurable": {"thread_id": rfq_id}, "recursion_limit": 100}


async def _drive(rfq_id: str, payload: Any) -> None:
    async with _locks[rfq_id]:
        try:
            await get_graph().ainvoke(payload, config_for(rfq_id))
        except Exception as exc:
            log.exception("Graph run failed for %s", rfq_id)
            await set_status(rfq_id, "FAILED", error=str(exc)[:2000])
            await alert_service.emit(
                f"Pipeline error: {exc}", rfq_id=rfq_id, level="critical", kind="pipeline_error"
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
    return _spawn(_drive(rfq_id, None))


def resume(rfq_id: str, value: Any) -> asyncio.Task:
    return _spawn(_drive(rfq_id, Command(resume=value)))


async def snapshot(rfq_id: str):
    return await get_graph().aget_state(config_for(rfq_id))


async def paused_at(rfq_id: str) -> Optional[str]:
    """Name of the node the thread is paused before/in, or None if idle/finished."""
    snap = await snapshot(rfq_id)
    if not snap or not snap.next:
        return None
    return snap.next[0]


async def update_state(rfq_id: str, values: dict, as_node: Optional[str] = None) -> None:
    async with _locks[rfq_id]:
        await get_graph().aupdate_state(config_for(rfq_id), values, as_node=as_node)


def is_busy(rfq_id: str) -> bool:
    return _locks[rfq_id].locked()


async def wake_if_waiting(rfq_id: str) -> bool:
    """Called by the Gmail listener: resume only if the thread is parked in await_quotes."""
    if is_busy(rfq_id):
        return False  # the running step will pick up the reply from the DB
    if await paused_at(rfq_id) == "await_quotes":
        resume(rfq_id, {"wake": "new_reply"})
        return True
    return False


async def shutdown() -> None:
    for t in list(_tasks):
        t.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
