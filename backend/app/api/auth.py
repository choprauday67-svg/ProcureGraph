"""Gmail OAuth routes."""
from __future__ import annotations

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse

from app.config import get_settings
from app.services import alert_service, gmail_service

router = APIRouter(prefix="/api/auth/gmail", tags=["auth"])
log = logging.getLogger(__name__)


@router.get("/start")
async def start(login_hint: str | None = None):
    # login_hint only pre-selects the account in Google's chooser; Google still decides who signs in.
    hint = login_hint.strip() if login_hint and "@" in login_hint and len(login_hint) <= 254 else None
    try:
        return RedirectResponse(gmail_service.build_auth_url(hint), status_code=302)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/callback")
async def callback(code: str | None = None, state: str | None = None, error: str | None = None):
    front = get_settings().frontend_url
    if error or not code or not state:
        return RedirectResponse(f"{front}/start?{urlencode({'gmail': 'error', 'reason': error or 'missing_code'})}")
    try:
        email = await gmail_service.exchange_code(code, state)
    except Exception as exc:
        log.exception("OAuth exchange failed")
        return RedirectResponse(f"{front}/start?{urlencode({'gmail': 'error', 'reason': str(exc)[:200]})}")
    await alert_service.emit(f"Gmail connected as {email}", level="success", kind="gmail_connected")
    await alert_service.audit("gmail_connected", rfq_id=None, actor="human", data={"email": email})
    return RedirectResponse(f"{front}/start?gmail=connected")


@router.get("/status")
async def status():
    return await gmail_service.connection_status()


@router.post("/disconnect")
async def disconnect():
    await gmail_service.disconnect()
    await alert_service.audit("gmail_disconnected", rfq_id=None, actor="human")
    return {"connected": False}
