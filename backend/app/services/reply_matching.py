"""Decide which RFQ and vendor an incoming email belongs to. Pure functions; the listener loads the data.

Order of trust:
  1. Gmail thread id        - whoever at the vendor replies, it is still that vendor's thread
  2. In-Reply-To/References - survives a broken Gmail thread (forwarded internally, changed subject)
  3. RFQ tag + sender       - a brand new email that mentions [PG-2026-XXXX] in the subject or body
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Optional, Protocol

import tldextract

_extract = tldextract.TLDExtract(suffix_list_urls=())

RFQ_TAG = re.compile(r"\b(PG-\d{4}-[0-9A-F]{4})\b", re.I)
_SANDBOX_VENDOR = re.compile(r"\(sandbox: ([0-9a-f]{8})\)", re.I)  # added to subjects by outreach.send_one
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")

# Sharing one of these domains says nothing about two people working for the same company.
PUBLIC_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "yahoo.co.in",
    "ymail.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "zoho.com", "zohomail.in",
    "rediffmail.com", "gmx.com", "mail.com", "yandex.com", "qq.com", "163.com", "126.com",
}

MatchMethod = Literal["thread", "headers", "tag_sender", "tag_unknown_sender"]
MailKind = Literal["reply", "auto_reply", "bounce"]


def sender_domain(address: str) -> str:
    """Registered domain of an address: 'Asha <a@mail.acme.co.in>' -> 'acme.co.in'."""
    host = address.rsplit("@", 1)[-1].strip(" >\t").lower()
    e = _extract(host)
    return f"{e.domain}.{e.suffix}" if e.suffix else host


def message_ids(*headers: Optional[str]) -> list[str]:
    return list(dict.fromkeys(m for h in headers for m in _MESSAGE_ID.findall(h or "")))


class Incoming(Protocol):
    thread_id: str
    from_email: str
    subject: str
    body_text: str
    body_html: str
    in_reply_to: str
    references: str


@dataclass
class OutboundRef:
    """One vendor we contacted for one of this mailbox owner's RFQs."""

    rfq_id: str
    vendor_id: str
    gmail_thread_id: Optional[str] = None
    message_ids: set[str] = field(default_factory=set)  # our RFQ and follow-ups, plus the vendor's earlier replies
    vendor_domain: str = ""
    contact_email: str = ""
    sandbox: bool = False


@dataclass(frozen=True)
class Match:
    rfq_id: str
    vendor_id: Optional[str]
    method: MatchMethod


def _by_sender(refs: list[OutboundRef], from_email: str) -> list[OutboundRef]:
    """Exact contact address first, then the company domain."""
    exact = [r for r in refs if r.contact_email and r.contact_email.lower() == from_email]
    if exact:
        return exact
    dom = sender_domain(from_email)
    if dom in PUBLIC_MAIL_DOMAINS:
        return []
    return [r for r in refs if dom in {r.vendor_domain.lower(), sender_domain(r.contact_email)}]


def _pick(refs: list[OutboundRef], msg: Incoming, method: MatchMethod) -> Optional[Match]:
    """Narrow several candidates down to one vendor; never guess between two different RFQs."""
    if len(refs) > 1:
        refs = _by_sender(refs, msg.from_email) or refs
    if not refs or len({r.rfq_id for r in refs}) > 1:
        return None
    vendors = {r.vendor_id for r in refs}
    return Match(refs[0].rfq_id, vendors.pop() if len(vendors) == 1 else None, method)


def match_reply(msg: Incoming, refs: list[OutboundRef], mailbox: str) -> Optional[Match]:
    """`refs` must already be limited to this mailbox owner's RFQs: that is the multi-user boundary."""
    if msg.from_email == mailbox.lower():
        # Live RFQs: mail from the buyer is the buyer talking, not a quote. In sandbox mode the buyer
        # plays the vendor from the same inbox, so it does count.
        refs = [r for r in refs if r.sandbox]
    if not refs:
        return None

    ids = set(message_ids(msg.in_reply_to, msg.references))
    by_headers = [r for r in refs if ids & r.message_ids]
    in_thread = [r for r in refs if r.gmail_thread_id and r.gmail_thread_id == msg.thread_id]
    if in_thread:
        # Two RFQs merged into one Gmail thread: the headers say which one is being answered.
        both = [r for r in in_thread if r in by_headers]
        match = _pick(both or in_thread, msg, "thread")
        if match:
            return match
    if by_headers:
        match = _pick(by_headers, msg, "headers")
        if match:
            return match

    def tagged(text: str) -> list[OutboundRef]:
        tags = {t.upper() for t in RFQ_TAG.findall(text or "")}
        return [r for r in refs if r.rfq_id in tags]

    in_subject = tagged(msg.subject)
    candidates = in_subject or tagged(f"{msg.body_text}\n{msg.body_html}")
    if not candidates:
        return None
    m = _SANDBOX_VENDOR.search(msg.subject or "")
    sandboxed = [r for r in candidates if m and r.sandbox and r.vendor_id.startswith(m.group(1).lower())]
    known = sandboxed or _by_sender(candidates, msg.from_email)
    if known:
        match = _pick(known, msg, "tag_sender")
        if match and match.vendor_id:
            return match
    # Nobody we contacted. A tag in the subject is kept for a human to look at; a mention deep in some
    # unrelated email is not.
    if in_subject and len({r.rfq_id for r in in_subject}) == 1:
        return Match(in_subject[0].rfq_id, None, "tag_unknown_sender")
    return None


def classify(*, from_email: str, auto_submitted: str, content_type: str, has_attachments: bool) -> MailKind:
    """Bounces and out-of-office notices land in the RFQ's thread but are not quotes."""
    local = from_email.split("@", 1)[0].lower()
    if local in {"mailer-daemon", "postmaster"} or "report-type=delivery-status" in content_type.lower().replace('"', ""):
        return "bounce"
    if auto_submitted.lower().startswith("auto-replied") and not has_attachments:
        return "auto_reply"
    return "reply"
