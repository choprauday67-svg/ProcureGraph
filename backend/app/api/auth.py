"""Sign-in: each person signs in with their own Google account, which also connects their Gmail."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from app import demo
from app.api.demo import everyone, per_visitor
from app.api.deps import SESSION_KEY, current_user, session_user
from app.config import get_settings
from app.db.models import User
from app.db.session import session_scope
from app.demo import workspace
from app.services import alert_service, gmail_service

router = APIRouter(prefix="/api/auth", tags=["auth"])
log = logging.getLogger(__name__)


@router.get("/gmail/start")
async def start(login_hint: str | None = None):
    # login_hint only pre-selects the account in Google's chooser; Google still decides who signs in.
    hint = login_hint.strip() if login_hint and "@" in login_hint and len(login_hint) <= 254 else None
    try:
        return RedirectResponse(gmail_service.build_auth_url(hint), status_code=302)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/gmail/callback")
async def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    front = get_settings().frontend_url
    if error or not code or not state:
        return RedirectResponse(f"{front}/start?{urlencode({'gmail': 'error', 'reason': error or 'missing_code'})}")
    try:
        email = await gmail_service.exchange_code(code, state)
    except Exception as exc:
        log.exception("OAuth exchange failed")
        return RedirectResponse(f"{front}/start?{urlencode({'gmail': 'error', 'reason': str(exc)[:200]})}")

    now = datetime.now(timezone.utc)
    async with session_scope() as s:
        user = await s.get(User, email)
        first_time = user is None
        if first_time:
            user = User(email=email)
            s.add(user)
        user.last_login_at = now

    # New session id on every sign-in: never carry an old cookie's contents across accounts.
    request.session.clear()
    request.session[SESSION_KEY] = email
    if first_time:
        await alert_service.emit("Welcome to ProcureGraph. Your Gmail is connected.", level="success",
                                 kind="gmail_connected", user_email=email)
    await alert_service.audit("signed_in", rfq_id=None, actor="human", data={"email": email, "first_time": first_time})
    return RedirectResponse(f"{front}/start?gmail=connected")


@router.post("/demo")
async def start_demo(request: Request, background: BackgroundTasks):
    """Sign a guest in to a private sample workspace. No Google account, and no outside service is called."""
    if not get_settings().demo_enabled:
        raise HTTPException(404, "The demo is turned off")
    per_visitor.check(request.client.host if request.client else "unknown")
    everyone.check("all")
    user, rfq_id = await workspace.open_workspace(session_user(request))
    request.session.clear()
    request.session[SESSION_KEY] = user
    background.add_task(workspace.purge_workspaces)
    return {"email": demo.DEMO_EMAIL, "demo": True, "rfq_id": rfq_id}


@router.get("/me")
async def me(user: str = Depends(current_user)):
    async with session_scope() as s:
        row = await s.get(User, user)
    return {
        "email": demo.DEMO_EMAIL if demo.is_demo(user) else user,
        "demo": demo.is_demo(user),
        "plan": row.plan if row else "free",
        "gmail": await gmail_service.connection_status(user),
    }


@router.get("/gmail/status")
async def status(request: Request):
    return await gmail_service.connection_status(session_user(request))


@router.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return {"signed_in": False}


@router.post("/gmail/disconnect")
async def disconnect(request: Request, user: str = Depends(current_user)):
    """Revoke this user's Gmail access and sign them out. Their requests stay for when they come back."""
    await gmail_service.disconnect(user)
    await alert_service.audit("gmail_disconnected", rfq_id=None, actor="human", data={"email": user})
    request.session.clear()
    return {"connected": False}
