"""Demo workspace controls. They always act on the caller's own workspace, so no id is accepted."""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException

from app.agent.runner import RFQBusy
from app.api.deps import current_user
from app.demo import is_demo, workspace

router = APIRouter(prefix="/api/demo", tags=["demo"])


class RateLimit:
    """At most `limit` calls per key per window. In memory: the app runs as one instance."""

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit, self.window = limit, window_seconds
        self.calls: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        for k in [k for k, q in self.calls.items() if not q or q[-1] < now - self.window]:
            del self.calls[k]
        q = self.calls[key]
        while q and q[0] < now - self.window:
            q.popleft()
        if len(q) >= self.limit:
            raise HTTPException(429, "Too many demo requests. Please try again in a few minutes.")
        q.append(now)


per_visitor = RateLimit(20, 600)
everyone = RateLimit(120, 600)
resets = RateLimit(10, 600)


async def demo_user(user: str = Depends(current_user)) -> str:
    if not is_demo(user):
        raise HTTPException(403, "Only available in the demo workspace")
    return user


@router.post("/simulate-reply")
async def simulate_reply(user: str = Depends(demo_user)):
    try:
        return await workspace.simulate_reply(user)
    except RFQBusy as exc:
        raise HTTPException(409, "Still working on the last step. Try again in a moment.") from exc
    except workspace.DemoExhausted as exc:
        raise HTTPException(410, "All sample replies have been played. Reset the demo to start again.") from exc


@router.post("/reset")
async def reset(user: str = Depends(demo_user)):
    resets.check(user)
    try:
        return {"rfq_id": await workspace.reset_workspace(user)}
    except RFQBusy as exc:
        raise HTTPException(409, "Still working on the last step. Try again in a moment.") from exc
