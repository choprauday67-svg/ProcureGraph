"""Application settings and Fernet encryption helpers."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.costing import FxTable

BACKEND_DIR = Path(__file__).resolve().parent.parent

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BACKEND_DIR / ".env", BACKEND_DIR.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    encryption_key: str = ""
    session_secret: str = "dev-insecure-change-me"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.1-flash-lite"
    gemini_timeout_seconds: float = 25.0

    tavily_api_key: str = ""
    max_vendors: int = 12

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/auth/gmail/callback"

    # Safety lock: while true, email can only go to the connected Gmail address itself or to
    # SANDBOX_ALLOWED_RECIPIENTS. Real vendors can't be contacted until you set this to false.
    sandbox_only: bool = True
    sandbox_allowed_recipients: str = ""  # comma-separated extra test inboxes

    frontend_url: str = "http://localhost:5173"
    frontend_dist: str = ""  # path to the built frontend (frontend/dist); set in production only
    gmail_poll_seconds: int = 30

    # "Try live demo": a private sample workspace without sign-in. It never calls Gmail, Gemini or Tavily.
    demo_enabled: bool = True

    # Exchange rates used to compare quotes in different currencies: 1 unit = N of the reference currency.
    # Empty means foreign-currency quotes are flagged and left out of the ranking, never compared raw.
    fx_reference_currency: str = "INR"
    fx_rates: str = ""  # e.g. "USD=83.2,EUR=90.5"
    log_level: str = "INFO"

    @field_validator("*", mode="before")
    @classmethod
    def _trim(cls, v):
        """Values pasted into a hosting dashboard often pick up a line break, which breaks URLs and keys."""
        return v.strip() if isinstance(v, str) else v

    @field_validator("frontend_url")
    @classmethod
    def _no_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")  # we append paths such as /start to it

    # ---- derived DSNs -------------------------------------------------
    def _split(self):
        if not self.database_url:
            raise RuntimeError("DATABASE_URL is not configured")
        parts = urlsplit(self.database_url)
        query = dict(parse_qsl(parts.query))
        return parts, query

    @property
    def sqlalchemy_dsn(self) -> str:
        """asyncpg DSN: libpq-only params (sslmode, channel_binding) are stripped; SSL goes via connect_args."""
        parts, query = self._split()
        for k in ("sslmode", "channel_binding", "options"):
            query.pop(k, None)
        return urlunsplit(("postgresql+asyncpg", parts.netloc, parts.path, urlencode(query), ""))

    @property
    def db_requires_ssl(self) -> bool:
        _, query = self._split()
        mode = query.get("sslmode", "")
        host = urlsplit(self.database_url).hostname or ""
        return mode in {"require", "verify-ca", "verify-full"} or host.endswith("neon.tech")

    @property
    def psycopg_dsn(self) -> str:
        """libpq DSN for psycopg (LangGraph PostgresSaver)."""
        parts, query = self._split()
        if self.db_requires_ssl:
            query.setdefault("sslmode", "require")
        return urlunsplit(("postgresql", parts.netloc, parts.path, urlencode(query), ""))

    @property
    def sandbox_allowlist(self) -> set[str]:
        return {e.strip().lower() for e in self.sandbox_allowed_recipients.split(",") if e.strip()}

    @property
    def fx(self) -> FxTable:
        return FxTable.parse(self.fx_reference_currency, self.fx_rates)

    @property
    def cookie_secure(self) -> bool:
        return self.frontend_url.startswith("https://")

    @property
    def gmail_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()


# ---- Fernet helpers ---------------------------------------------------
@lru_cache
def _fernet() -> Fernet:
    key = get_settings().encryption_key
    if not key:
        raise RuntimeError(
            "ENCRYPTION_KEY is not set. Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )
    return Fernet(key.encode())


def encrypt(plaintext: str | None) -> str | None:
    if plaintext is None:
        return None
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str | None) -> str | None:
    if ciphertext is None:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:  # key rotated or data tampered
        raise RuntimeError("Unable to decrypt stored token (wrong ENCRYPTION_KEY?)") from exc
