from app.agent.nodes.evaluator import assess_quote
from app.db.models import SentThread
from app.services.search_service import (
    Candidate,
    build_queries,
    extract_emails,
    is_blocked,
    registered_domain,
)

SPEC = {"item": "Business laptop", "quantity": 500, "currency": "INR", "target_budget_per_unit": 55000, "deadline_days": 21,
        "delivery_location": "Bengaluru, India", "specs": [{"name": "RAM", "value": "16GB"}]}


def _q(**kw):
    base = dict(quote_status="complete_quote", unit_price=52000, currency="INR", lead_time_days=14,
                missing_fields=[], specs_matched=True, confidence_score=0.9, anomalies_or_notes=[])
    base.update(kw)
    return base


def test_good_quote_has_no_exceptions():
    assert assess_quote(_q(), SPEC)[0] == []


def test_over_budget():
    reasons, sev = assess_quote(_q(unit_price=70000), SPEC)
    assert any("Over budget" in r for r in reasons) and sev == "critical"


def test_lead_time_too_long():
    reasons, _ = assess_quote(_q(lead_time_days=40), SPEC)
    assert any("Lead time" in r for r in reasons)


def test_missing_fields_and_clarification():
    reasons, sev = assess_quote(_q(quote_status="clarification_needed", unit_price=None, missing_fields=["unit_price"]), SPEC)
    assert sev == "critical" and any("clarification" in r for r in reasons)


def test_declined_is_not_exception():
    assert assess_quote(_q(quote_status="declined"), SPEC)[0] == []


def test_currency_mismatch_flagged():
    reasons, _ = assess_quote(_q(currency="USD", unit_price=600), SPEC)
    assert any("verify conversion" in r for r in reasons)


# ---------------------------------------------------------------- discovery helpers
def test_email_extraction_filters_junk():
    text = 'Contact sales@acme-it.in or <a href="mailto:corporate@acme-it.in">us</a>. img logo@2x.png noreply@acme-it.in'
    assert extract_emails(text) == ["corporate@acme-it.in", "sales@acme-it.in"]


def test_best_email_prefers_own_domain_sales():
    c = Candidate(domain="acme-it.in", website="https://acme-it.in",
                  emails=[("info@gmail.com", "u1"), ("support@acme-it.in", "u2"), ("sales@acme-it.in", "u3")])
    assert c.best_email == ("sales@acme-it.in", "u3")


def test_registered_domain_and_blocklist():
    assert registered_domain("https://www.shop.acme.co.in/contact") == "acme.co.in"
    assert is_blocked("amazon.in") and is_blocked("indiamart.com")
    assert not is_blocked("acme.co.in")


def test_queries_use_spec():
    qs = build_queries(SPEC)
    assert 3 <= len(qs) <= 5 and all("Bengaluru" in q for q in qs)


def test_idempotency_constraint_declared():
    names = {c.name for c in SentThread.__table__.constraints}
    assert "uq_sent_rfq_vendor" in names


def test_sandbox_lock_only_allows_own_inbox(monkeypatch):
    from app.config import get_settings
    from app.services import gmail_service
    s = get_settings()
    monkeypatch.setattr(s, "sandbox_only", True)
    monkeypatch.setattr(s, "sandbox_allowed_recipients", "qa@test.example")
    me = "owner@gmail.com"
    assert gmail_service.sandbox_allowed("Owner@Gmail.com", me)
    assert gmail_service.sandbox_allowed("Owner <owner@gmail.com>", me)
    assert gmail_service.sandbox_allowed("qa@test.example", me)
    assert not gmail_service.sandbox_allowed("sales@realvendor.com", me)
    assert not gmail_service.sandbox_allowed("owner@gmail.com.evil.com", me)
    monkeypatch.setattr(s, "sandbox_only", False)
    assert gmail_service.sandbox_allowed("sales@realvendor.com", me)


async def test_send_message_refuses_real_vendor_when_locked(monkeypatch):
    import pytest
    from app.config import get_settings
    from app.services import gmail_service
    monkeypatch.setattr(get_settings(), "sandbox_only", True)

    async def fake_creds(user):
        return object()
    called = []
    monkeypatch.setattr(gmail_service, "_load_credentials", fake_creds)
    monkeypatch.setattr(gmail_service, "_call", lambda *a, **k: called.append(1))
    with pytest.raises(gmail_service.SandboxViolation):
        await gmail_service.send_message(to="sales@realvendor.com", subject="x", body="y", owner="owner@gmail.com")
    assert not called


async def test_one_user_can_never_email_another_users_inbox(monkeypatch):
    """With many users, each user's sandbox is their own inbox only: A's run can't mail B."""
    import pytest
    from app.config import get_settings
    from app.services import gmail_service
    monkeypatch.setattr(get_settings(), "sandbox_only", True)
    monkeypatch.setattr(get_settings(), "sandbox_allowed_recipients", "")

    seen = []

    async def fake_creds(user):
        seen.append(user)
        return object()
    called = []
    monkeypatch.setattr(gmail_service, "_load_credentials", fake_creds)
    monkeypatch.setattr(gmail_service, "_call", lambda *a, **k: called.append(a[0]))
    with pytest.raises(gmail_service.SandboxViolation):
        await gmail_service.send_message(to="bob@example.com", subject="x", body="y", owner="alice@example.com")
    assert not called
    assert seen == ["alice@example.com"]  # credentials are only ever loaded for the RFQ's owner


async def test_followup_never_answers_vendor_questions(monkeypatch):
    from app.agent.nodes import evaluator

    async def fake_llm(system, user, temperature=0.3):
        assert "Should Windows be preinstalled" not in user  # the model never sees the questions
        return "Dear V,\n\nPlease send your unit price.\n\nANSWERS_GO_HERE\nProcurement Team"
    monkeypatch.setattr(evaluator, "llm_text", fake_llm)
    q = {"vendor_name": "V", "missing_fields": ["unit_price"],
         "anomalies_or_notes": ["Vendor question: Should Windows be preinstalled?"]}
    _, body = await evaluator.draft_followup({"quantity": 500, "item": "laptop"}, q, ["Vendor needs clarification"], "PG-2026-0001")
    assert "1. Should Windows be preinstalled?" in body
    assert evaluator.ANSWER_PLACEHOLDER in body
    assert "ANSWERS_GO_HERE" not in body
