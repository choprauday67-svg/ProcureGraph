"""Who is asking: the signed-in user from the session cookie, and ownership checks for their data."""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from app import demo
from app.db.models import RFQ, User
from app.db.session import session_scope

SESSION_KEY = "user"


def session_user(request: Request) -> Optional[str]:
    return request.session.get(SESSION_KEY)


async def current_user(request: Request) -> str:
    email = session_user(request)
    if not email:
        raise HTTPException(401, "Sign in to continue")
    async with session_scope() as s:
        if await s.get(User, email) is None:  # account removed: drop the stale cookie
            request.session.clear()
            raise HTTPException(401, "Sign in to continue")
    demo.enter(email)  # this request, and any run it starts, can't reach outside services for a demo user
    return email


async def live_only(user: str = Depends(current_user)) -> None:
    """For actions that need real vendors, mail or AI calls."""
    if demo.is_demo(user):
        raise HTTPException(403, "This is the demo workspace. Sign in with Google to run your own request.")


async def require_rfq_owner(request: Request, user: str = Depends(current_user)) -> None:
    """Router-level guard: any route with an {rfq_id} only works for that request's owner.

    Someone else's request answers 404, the same as one that doesn't exist, so ids can't be probed.
    """
    rfq_id = request.path_params.get("rfq_id")
    if not rfq_id:
        return
    async with session_scope() as s:
        owner = (await s.execute(select(RFQ.user_id).where(RFQ.id == rfq_id))).scalar_one_or_none()
    if owner != user:
        raise HTTPException(404, "RFQ not found")
