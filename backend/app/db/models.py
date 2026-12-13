"""SQLAlchemy models for ProcureGraph (app tables; LangGraph owns its own checkpoint tables)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(TimestampMixin, Base):
    """A ProcureGraph account. Identity is the Google account the person signs in with."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    name: Mapped[Optional[str]] = mapped_column(String(200))
    plan: Mapped[str] = mapped_column(String(16), default="free", server_default="free")
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class OAuthToken(Base):
    """Encrypted Gmail OAuth credentials (Fernet)."""

    __tablename__ = "oauth_tokens"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    enc_access_token: Mapped[Optional[str]] = mapped_column(Text)
    enc_refresh_token: Mapped[Optional[str]] = mapped_column(Text)
    expiry: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    scopes: Mapped[list[str]] = mapped_column(JSONB, default=list)
    last_history_id: Mapped[Optional[str]] = mapped_column(String(64))
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RFQ(TimestampMixin, Base):
    __tablename__ = "rfqs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # PG-2026-8F3A
    user_id: Mapped[str] = mapped_column(String(320), index=True)
    raw_prompt: Mapped[str] = mapped_column(Text)
    sandbox_redirect_email: Mapped[Optional[str]] = mapped_column(String(320))
    rfq_spec: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(40), default="INTAKE", index=True)
    error: Mapped[Optional[str]] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    vendors: Mapped[list["Vendor"]] = relationship(back_populates="rfq", cascade="all, delete-orphan")


class Vendor(TimestampMixin, Base):
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("rfq_id", "domain", name="uq_vendor_rfq_domain"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[str] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    website: Mapped[Optional[str]] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(String(255))
    contact_email: Mapped[Optional[str]] = mapped_column(String(320))
    contact_source_url: Mapped[Optional[str]] = mapped_column(Text)
    bulk_fit_score: Mapped[int] = mapped_column(Integer, default=0)
    fit_reasoning: Mapped[Optional[str]] = mapped_column(Text)
    source_urls: Mapped[list[str]] = mapped_column(JSONB, default=list)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    manually_added: Mapped[bool] = mapped_column(Boolean, default=False)

    rfq: Mapped[RFQ] = relationship(back_populates="vendors")


class SentThread(TimestampMixin, Base):
    """One outbound RFQ per (rfq, vendor). The unique constraint is the idempotency guard."""

    __tablename__ = "sent_threads"
    __table_args__ = (UniqueConstraint("rfq_id", "vendor_id", name="uq_sent_rfq_vendor"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[str] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"))
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True)
    to_address: Mapped[str] = mapped_column(String(320))
    intended_address: Mapped[Optional[str]] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PENDING|SENT|FAILED
    gmail_thread_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    gmail_message_id: Mapped[Optional[str]] = mapped_column(String(64))
    rfc822_message_id: Mapped[Optional[str]] = mapped_column(Text)
    error: Mapped[Optional[str]] = mapped_column(Text)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class InboundMessage(TimestampMixin, Base):
    """Audit record of every captured vendor reply."""

    __tablename__ = "inbound_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[str] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    vendor_id: Mapped[Optional[str]] = mapped_column(ForeignKey("vendors.id", ondelete="SET NULL"))
    gmail_message_id: Mapped[str] = mapped_column(String(64), unique=True)
    gmail_thread_id: Mapped[str] = mapped_column(String(64), index=True)
    from_addr: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    body_text: Mapped[Optional[str]] = mapped_column(Text)
    body_html: Mapped[Optional[str]] = mapped_column(Text)
    attachments_meta: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    detected_format: Mapped[Optional[str]] = mapped_column(String(32))
    extracted_text: Mapped[Optional[str]] = mapped_column(Text)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)


class Attachment(TimestampMixin, Base):
    __tablename__ = "attachments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    inbound_message_id: Mapped[str] = mapped_column(
        ForeignKey("inbound_messages.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[Optional[bytes]] = mapped_column()  # LargeBinary via type inference


class Quote(TimestampMixin, Base):
    __tablename__ = "quotes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[str] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    vendor_id: Mapped[Optional[str]] = mapped_column(ForeignKey("vendors.id", ondelete="SET NULL"))
    inbound_message_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("inbound_messages.id", ondelete="SET NULL")
    )
    normalized: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source_format: Mapped[str] = mapped_column(String(32))
    quote_status: Mapped[str] = mapped_column(String(32))
    total_landed_cost: Mapped[Optional[float]] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)


class Alert(TimestampMixin, Base):
    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_created", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[Optional[str]] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    user_email: Mapped[Optional[str]] = mapped_column(String(320), index=True)  # whose feed it appears in
    level: Mapped[str] = mapped_column(String(16), default="info")  # info|success|warning|critical
    kind: Mapped[str] = mapped_column(String(48))
    message: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    read: Mapped[bool] = mapped_column(Boolean, default=False)


class FollowUp(TimestampMixin, Base):
    __tablename__ = "follow_ups"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[str] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"))
    quote_id: Mapped[Optional[str]] = mapped_column(ForeignKey("quotes.id", ondelete="SET NULL"))
    reasons: Mapped[list[str]] = mapped_column(JSONB, default=list)
    draft_subject: Mapped[str] = mapped_column(Text)
    draft_body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")  # DRAFT|APPROVED|SENT|SKIPPED|FAILED
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    gmail_message_id: Mapped[Optional[str]] = mapped_column(String(64))


class AuditEvent(TimestampMixin, Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    rfq_id: Mapped[Optional[str]] = mapped_column(ForeignKey("rfqs.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(16))  # human|system|vendor
    event: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
