"""Gmail OAuth 2.0 flow, encrypted token storage, sending, thread polling and attachment extraction.

All google-api-python-client calls are blocking, so they run in worker threads. A fresh service
object is built per call because httplib2 is not thread-safe.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr, parsedate_to_datetime
from typing import Any, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from sqlalchemy import select

from app import demo
from app.config import GMAIL_SCOPES, decrypt, encrypt, get_settings
from app.db.models import OAuthToken
from app.db.session import session_scope

log = logging.getLogger(__name__)

TOKEN_URI = "https://oauth2.googleapis.com/token"
PROCESSED_LABEL = "ProcureGraph/Processed"
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
OUTBOUND_HEADER = "X-ProcureGraph-Outbound"


class GmailNotConnected(RuntimeError):
    pass


class SandboxViolation(RuntimeError):
    """Raised when SANDBOX_ONLY is on and a send targets anyone but an allowed test inbox."""


def sandbox_allowed(recipient: str, connected_email: str) -> bool:
    s = get_settings()
    if not s.sandbox_only:
        return True
    addr = parseaddr(recipient)[1].lower()
    return addr == connected_email.lower() or addr in s.sandbox_allowlist


# ---------------------------------------------------------------------------
# OAuth flow
# ---------------------------------------------------------------------------
# state nonce -> (PKCE code_verifier, created_at). Single-process app, so memory is fine.
_pending_states: dict[str, tuple[Optional[str], float]] = {}
_STATE_TTL = 600


def _client_config() -> dict:
    s = get_settings()
    if not s.gmail_configured:
        raise RuntimeError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not configured")
    return {
        "web": {
            "client_id": s.google_client_id,
            "client_secret": s.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
            "redirect_uris": [s.google_redirect_uri],
        }
    }


def _new_flow(state: Optional[str] = None) -> Flow:
    flow = Flow.from_client_config(_client_config(), scopes=GMAIL_SCOPES, state=state)
    flow.redirect_uri = get_settings().google_redirect_uri
    return flow


def build_auth_url(login_hint: str | None = None) -> str:
    now = time.time()
    for k, (_, ts) in list(_pending_states.items()):
        if now - ts > _STATE_TTL:
            _pending_states.pop(k, None)
    state = secrets.token_urlsafe(24)
    flow = _new_flow(state=state)
    extra = {"login_hint": login_hint} if login_hint else {}
    url, _ = flow.authorization_url(
        access_type="offline", prompt="consent", include_granted_scopes="true", **extra
    )
    _pending_states[state] = (getattr(flow, "code_verifier", None), now)
    return url


async def exchange_code(code: str, state: str) -> str:
    """Exchange the auth code, persist encrypted tokens, return the connected Gmail address."""
    entry = _pending_states.pop(state, None)
    if entry is None or time.time() - entry[1] > _STATE_TTL:
        raise ValueError("Invalid or expired OAuth state")
    verifier = entry[0]

    def _exchange() -> tuple[Credentials, dict]:
        flow = _new_flow(state=state)
        if verifier:
            flow.code_verifier = verifier
        flow.fetch_token(code=code)
        creds = flow.credentials
        svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
        profile = svc.users().getProfile(userId="me").execute()
        return creds, profile

    creds, profile = await asyncio.to_thread(_exchange)
    email = profile["emailAddress"].lower()
    async with session_scope() as s:
        # one mailbox per user; signing in again refreshes that user's tokens only
        row = await s.get(OAuthToken, email)
        if row is None:
            row = OAuthToken(user_email=email)
            s.add(row)
        row.enc_access_token = encrypt(creds.token)
        if creds.refresh_token:
            row.enc_refresh_token = encrypt(creds.refresh_token)
        row.expiry = creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None
        row.scopes = list(creds.scopes or GMAIL_SCOPES)
        row.last_history_id = str(profile.get("historyId"))
    log.info("Gmail connected: %s", email)
    return email


async def connection_status(user: Optional[str]) -> dict[str, Any]:
    configured = get_settings().gmail_configured
    if not user:
        return {"connected": False, "configured": configured}
    if demo.is_demo(user):
        return {"connected": False, "configured": configured, "email": demo.DEMO_EMAIL, "demo": True}
    async with session_scope() as s:
        row = await s.get(OAuthToken, user)
    if row is None:
        return {"connected": False, "configured": configured, "email": user}
    return {
        "connected": bool(row.enc_refresh_token),
        "configured": configured,
        "email": row.user_email,
        "connected_at": row.connected_at.isoformat() if row.connected_at else None,
        "scopes": row.scopes,
    }


async def disconnect(user: str) -> None:
    """Revoke and delete one user's Gmail tokens. Their requests stay; sending stops until they sign in again."""
    async with session_scope() as s:
        row = await s.get(OAuthToken, user)
        if row is None:
            return
        token = decrypt(row.enc_refresh_token) or decrypt(row.enc_access_token)
        if token:
            try:
                import httpx

                async with httpx.AsyncClient(timeout=10) as c:
                    await c.post("https://oauth2.googleapis.com/revoke", params={"token": token})
            except Exception as exc:  # best effort
                log.warning("Token revoke failed: %s", exc)
        await s.delete(row)
    _label_id_cache.pop(user, None)


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
async def connected_users() -> list[str]:
    async with session_scope() as s:
        rows = await s.execute(select(OAuthToken.user_email).where(OAuthToken.enc_refresh_token.is_not(None)))
        return list(rows.scalars())


async def rfq_owner(rfq_id: str) -> str:
    from app.db.models import RFQ

    async with session_scope() as s:
        rfq = await s.get(RFQ, rfq_id)
        if rfq is None:
            raise GmailNotConnected(f"Unknown RFQ {rfq_id}")
        return rfq.user_id


async def _load_credentials(user: str) -> Credentials:
    if demo.is_demo(user):
        raise demo.DemoModeBlocked("Gmail is off in the demo workspace")
    s_ = get_settings()
    async with session_scope() as s:
        row = await s.get(OAuthToken, user)
        if row is None or not row.enc_refresh_token:
            raise GmailNotConnected(f"Gmail is not connected for {user}")
        creds = Credentials(
            token=decrypt(row.enc_access_token),
            refresh_token=decrypt(row.enc_refresh_token),
            token_uri=TOKEN_URI,
            client_id=s_.google_client_id,
            client_secret=s_.google_client_secret,
            scopes=row.scopes or GMAIL_SCOPES,
        )
        if row.expiry:
            creds.expiry = row.expiry.astimezone(timezone.utc).replace(tzinfo=None)

    if not creds.valid:
        old = creds.token
        await asyncio.to_thread(creds.refresh, Request())
        if creds.token != old:
            async with session_scope() as s:
                row = await s.get(OAuthToken, user)
                if row:
                    row.enc_access_token = encrypt(creds.token)
                    row.expiry = creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None
                    if creds.refresh_token:
                        row.enc_refresh_token = encrypt(creds.refresh_token)
    return creds


async def _call(user: str, fn) -> Any:
    """Run fn(service) in a thread with that user's fresh credentials."""
    creds = await _load_credentials(user)

    def _run():
        svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return fn(svc)

    return await asyncio.to_thread(_run)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
@dataclass
class SentResult:
    gmail_message_id: str
    gmail_thread_id: str
    rfc822_message_id: str


async def send_message(
    to: str,
    subject: str,
    body: str,
    *,
    thread_id: Optional[str] = None,
    in_reply_to: Optional[str] = None,
    owner: str,
) -> SentResult:
    """Send from the owner's own Gmail. `owner` is the RFQ's user, never a shared account."""
    sender = owner
    if demo.is_demo(sender):  # recorded as sent, but nothing leaves the app
        fake = secrets.token_hex(8)
        return SentResult(f"demo-sent-{fake}", thread_id or f"demo-thread-{fake}", f"<{fake}@demo.procuregraph.local>")
    await _load_credentials(sender)
    # Hard safety lock, enforced at the only place mail leaves the app.
    if not sandbox_allowed(to, sender):
        raise SandboxViolation(
            f"SANDBOX_ONLY is on: refusing to email {to}. Only {sender} or SANDBOX_ALLOWED_RECIPIENTS may receive mail."
        )
    msg = EmailMessage()
    msg["To"] = to
    msg["From"] = sender
    msg["Subject"] = subject
    domain = sender.split("@", 1)[-1] or "procuregraph.local"
    message_id = make_msgid(idstring="procuregraph", domain=domain)
    msg["Message-ID"] = message_id
    msg[OUTBOUND_HEADER] = "1"  # lets the listener ignore our own mail even when sandbox == own inbox
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    payload: dict[str, Any] = {"raw": raw}
    if thread_id:
        payload["threadId"] = thread_id

    resp = await _call(sender, lambda svc: svc.users().messages().send(userId="me", body=payload).execute())
    # Gmail may rewrite Message-ID; read back the real one for reply correlation.
    rfc_id = message_id
    try:
        meta = await _call(sender,
            lambda svc: svc.users()
            .messages()
            .get(userId="me", id=resp["id"], format="metadata", metadataHeaders=["Message-ID"])
            .execute()
        )
        for h in meta.get("payload", {}).get("headers", []):
            if h["name"].lower() == "message-id":
                rfc_id = h["value"]
    except HttpError as exc:
        log.warning("Could not read back Message-ID: %s", exc)
    return SentResult(resp["id"], resp["threadId"], rfc_id)


# ---------------------------------------------------------------------------
# Receiving
# ---------------------------------------------------------------------------
@dataclass
class AttachmentData:
    filename: str
    mime_type: str
    size: int
    data: bytes


@dataclass
class FullMessage:
    id: str
    thread_id: str
    from_addr: str
    from_email: str
    to: str
    subject: str
    date: Optional[datetime]
    label_ids: list[str]
    is_own_outbound: bool = False
    rfc822_message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    auto_submitted: str = ""
    content_type: str = ""
    body_text: str = ""
    body_html: str = ""
    attachments: list[AttachmentData] = field(default_factory=list)


async def get_history_cursor(user: str) -> Optional[str]:
    async with session_scope() as s:
        row = await s.get(OAuthToken, user)
        if row is None:
            raise GmailNotConnected(f"Gmail is not connected for {user}")
        return row.last_history_id


async def save_history_cursor(email: str, history_id: str) -> None:
    async with session_scope() as s:
        row = await s.get(OAuthToken, email)
        if row:
            row.last_history_id = history_id


async def list_new_message_ids(
    user: str, since_history_id: Optional[str], rfq_ids: list[str] | None = None
) -> tuple[list[str], Optional[str]]:
    """Return (message ids added since cursor, new cursor).

    If the history has expired (Gmail keeps about a week), search for anything mentioning one of `rfq_ids`.
    """
    if since_history_id:
        try:
            ids: list[str] = []
            page_token = None
            latest = since_history_id
            while True:
                def _page(svc, pt=page_token):
                    return (
                        svc.users()
                        .history()
                        .list(
                            userId="me",
                            startHistoryId=since_history_id,
                            historyTypes=["messageAdded"],
                            pageToken=pt,
                        )
                        .execute()
                    )

                resp = await _call(user, _page)
                for h in resp.get("history", []):
                    for added in h.get("messagesAdded", []):
                        ids.append(added["message"]["id"])
                latest = resp.get("historyId", latest)
                page_token = resp.get("nextPageToken")
                if not page_token:
                    break
            return list(dict.fromkeys(ids)), str(latest)
        except HttpError as exc:
            if exc.resp is None or exc.resp.status != 404:
                raise
            log.warning("Gmail historyId expired; falling back to search")

    # Take the new cursor first: mail that arrives during the search is then seen by the next poll.
    profile = await _call(user, lambda svc: svc.users().getProfile(userId="me").execute())
    found: list[str] = []
    rfq_ids = rfq_ids or []
    for i in range(0, len(rfq_ids), 20):
        query = "{" + " ".join(f'"{r}"' for r in rfq_ids[i : i + 20]) + "} newer_than:60d"  # {a b} means a OR b
        page_token = None
        while True:
            def _search(svc, q=query, pt=page_token):
                return svc.users().messages().list(
                    userId="me", q=q, maxResults=100, pageToken=pt, includeSpamTrash=True).execute()

            resp = await _call(user, _search)
            found += [m["id"] for m in resp.get("messages", [])]
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
    return list(dict.fromkeys(found)), str(profile.get("historyId"))


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


async def get_message_full(user: str, message_id: str) -> FullMessage:
    msg = await _call(user,
        lambda svc: svc.users().messages().get(userId="me", id=message_id, format="full").execute()
    )
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    from_addr = headers.get("from", "")
    # Gmail's own receive time; the Date header is written by the sender and could reorder quote versions.
    date = None
    if msg.get("internalDate"):
        date = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=timezone.utc)
    else:
        try:
            date = parsedate_to_datetime(headers["date"]) if headers.get("date") else None
        except (TypeError, ValueError):
            pass

    out = FullMessage(
        id=msg["id"],
        thread_id=msg["threadId"],
        from_addr=from_addr,
        from_email=parseaddr(from_addr)[1].lower(),
        to=headers.get("to", ""),
        subject=headers.get("subject", ""),
        date=date,
        label_ids=msg.get("labelIds", []),
        is_own_outbound=OUTBOUND_HEADER.lower() in headers,
        rfc822_message_id=headers.get("message-id", ""),
        in_reply_to=headers.get("in-reply-to", ""),
        references=headers.get("references", ""),
        auto_submitted=headers.get("auto-submitted", ""),
        content_type=headers.get("content-type", ""),
    )

    pending_attachments: list[tuple[str, str, str, int]] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        body = part.get("body", {}) or {}
        filename = part.get("filename") or ""
        if filename:
            size = int(body.get("size", 0))
            if body.get("attachmentId"):
                pending_attachments.append((filename, mime, body["attachmentId"], size))
            elif body.get("data"):
                out.attachments.append(AttachmentData(filename, mime, size, _b64(body["data"])))
        elif mime == "text/plain" and body.get("data"):
            out.body_text += _b64(body["data"]).decode("utf-8", errors="replace")
        elif mime == "text/html" and body.get("data"):
            out.body_html += _b64(body["data"]).decode("utf-8", errors="replace")
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(msg.get("payload", {}))

    for filename, mime, att_id, size in pending_attachments:
        if size > MAX_ATTACHMENT_BYTES:
            log.warning("Skipping oversized attachment %s (%s bytes)", filename, size)
            continue
        att = await _call(user,
            lambda svc, a=att_id: svc.users()
            .messages()
            .attachments()
            .get(userId="me", messageId=message_id, id=a)
            .execute()
        )
        data = _b64(att.get("data", ""))
        out.attachments.append(AttachmentData(filename, mime, len(data), data))
    return out


_label_id_cache: dict[str, dict[str, str]] = {}  # per mailbox: label ids differ between accounts


async def mark_processed(user: str, message_id: str) -> None:
    """Add the ProcureGraph/Processed label (gmail.modify)."""
    try:
        cache = _label_id_cache.setdefault(user, {})
        if PROCESSED_LABEL not in cache:
            labels = await _call(user, lambda svc: svc.users().labels().list(userId="me").execute())
            for lb in labels.get("labels", []):
                if lb["name"] == PROCESSED_LABEL:
                    cache[PROCESSED_LABEL] = lb["id"]
            if PROCESSED_LABEL not in cache:
                created = await _call(user,
                    lambda svc: svc.users()
                    .labels()
                    .create(
                        userId="me",
                        body={
                            "name": PROCESSED_LABEL,
                            "labelListVisibility": "labelShow",
                            "messageListVisibility": "show",
                        },
                    )
                    .execute()
                )
                cache[PROCESSED_LABEL] = created["id"]
        label_id = cache[PROCESSED_LABEL]
        await _call(user,
            lambda svc: svc.users()
            .messages()
            .modify(userId="me", id=message_id, body={"addLabelIds": [label_id]})
            .execute()
        )
    except HttpError as exc:
        log.warning("Could not label message %s: %s", message_id, exc)
