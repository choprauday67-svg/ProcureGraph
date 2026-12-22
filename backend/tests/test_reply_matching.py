"""Which RFQ and vendor does an email belong to?"""
from types import SimpleNamespace

import pytest

from app.services.reply_matching import Match, OutboundRef, classify, match_reply

ME = "buyer@corp.com"
RFQ = "PG-2026-AB12"
ACME = OutboundRef(RFQ, "acme", "T1", {"<rfq1@corp.com>"}, "acme.co.in", "info@acme.co.in")
BETA = OutboundRef(RFQ, "beta", "T2", {"<rfq2@corp.com>"}, "beta.com", "beta.sales@gmail.com")
OTHER = OutboundRef("PG-2026-CD34", "acme2", "T3", {"<rfq3@corp.com>"}, "acme.co.in", "info@acme.co.in")
REFS = [ACME, BETA, OTHER]


def mail(sender, **kw):
    return SimpleNamespace(**{"thread_id": "new", "from_email": sender, "subject": "Quotation", "body_text": "",
                              "body_html": "", "in_reply_to": "", "references": "", **kw})


def test_different_sender_in_the_same_thread():
    assert match_reply(mail("sales@acme.co.in", thread_id="T1"), REFS, ME) == Match(RFQ, "acme", "thread")
    assert match_reply(mail("anyone@parent-group.com", thread_id="T1"), REFS, ME) == Match(RFQ, "acme", "thread")


@pytest.mark.parametrize("header", ["in_reply_to", "references"])
def test_headers_match_when_gmail_starts_a_new_thread(header):
    msg = mail("colleague@elsewhere.com", **{header: "<x@y> <rfq2@corp.com>"})
    assert match_reply(msg, REFS, ME) == Match(RFQ, "beta", "headers")


def test_tag_in_subject_or_body_plus_sender_domain():
    assert match_reply(mail("sales@mail.acme.co.in", subject=f"Quote [{RFQ}]"), REFS, ME) == Match(RFQ, "acme", "tag_sender")
    assert match_reply(mail("sales@acme.co.in", body_text=f"Ref {RFQ.lower()}: price 52,000"), REFS, ME) == Match(
        RFQ, "acme", "tag_sender")


def test_public_mail_domains_only_match_the_exact_address():
    subject = f"[{RFQ}]"
    assert match_reply(mail("beta.sales@gmail.com", subject=subject), REFS, ME).vendor_id == "beta"
    assert match_reply(mail("random@gmail.com", subject=subject), REFS, ME) == Match(RFQ, None, "tag_unknown_sender")


def test_no_guessing():
    assert match_reply(mail("sales@acme.co.in"), REFS, ME) is None  # known vendor, but which RFQ?
    assert match_reply(mail("news@site.com", body_text=f"see {RFQ}"), REFS, ME) is None  # a passing mention
    assert match_reply(mail("sales@acme.co.in", body_text=f"{RFQ} and {OTHER.rfq_id}"), REFS, ME) is None


def test_merged_thread_is_decided_by_headers():
    a, b = (OutboundRef(r, v, "T9", {m}, "acme.co.in") for r, v, m in [(RFQ, "a", "<a@x>"), ("PG-2026-CD34", "b", "<b@x>")])
    assert match_reply(mail("s@acme.co.in", thread_id="T9", in_reply_to="<b@x>"), [a, b], ME).vendor_id == "b"


def test_buyers_own_mail_is_a_quote_only_in_sandbox():
    assert match_reply(mail(ME, thread_id="T1"), REFS, ME) is None
    vid = "0123abcd-0000"
    sandbox = [OutboundRef(RFQ, vid, "S1", sandbox=True), OutboundRef(RFQ, "ffff0000-1", "S2", sandbox=True)]
    assert match_reply(mail(ME, thread_id="S1"), sandbox, ME).vendor_id == vid
    assert match_reply(mail(ME, subject=f"[{RFQ}] RFQ (sandbox: 0123abcd)"), sandbox, ME).vendor_id == vid


def test_another_users_rfq_is_never_matched():
    assert match_reply(mail("sales@acme.co.in", subject=f"[{RFQ}]", thread_id="T1"), [], ME) is None


def test_classify():
    base = dict(auto_submitted="", content_type="text/plain", has_attachments=False)
    assert classify(from_email="s@acme.com", **base) == "reply"
    assert classify(from_email="mailer-daemon@googlemail.com", **base) == "bounce"
    assert classify(from_email="s@acme.com", **{**base, "auto_submitted": "auto-replied"}) == "auto_reply"
    assert classify(from_email="s@acme.com", **{**base, "auto_submitted": "auto-replied", "has_attachments": True}) == "reply"
