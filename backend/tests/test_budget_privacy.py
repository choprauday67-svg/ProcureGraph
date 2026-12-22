"""The buyer's budget stays inside the app: vendors never see it, but over-budget quotes are still flagged."""
import pytest

from app.agent.common import reveals_budget, spec_summary
from app.agent.nodes import outreach
from app.agent.nodes.evaluator import assess_quote

SPEC = {"item": "Business laptop", "quantity": 500, "currency": "INR", "target_budget_per_unit": 60000, "deadline_days": 21,
        "delivery_location": "Bengaluru",
        "specs": [{"name": "RAM", "value": "16GB"}, {"name": "Max price", "value": "₹60,000"}],
        "additional_requirements": ["Onsite warranty", "Budget is 60k per unit", "Total should stay at 3 crore"]}
VENDOR = {"name": "Acme", "domain": "acme.example", "contact_email": "sales@acme.example",
          "fit_reasoning": "Sells laptops within the ₹60,000 budget."}


def leaks(text: str) -> bool:
    return any(x in text.lower() for x in ("budget", "60,000", "60000", "60k", "3 crore", "max price"))


@pytest.mark.parametrize("reply", [
    "Acme stood out, and our budget is INR 60,000 per unit.", "We can pay up to Rs. 59,000 each.", "We expect 60k a piece.",
    RuntimeError("Gemini is down"),
])
async def test_rfq_never_contains_the_budget(monkeypatch, reply):
    prompts = []

    async def fake_llm(system, user, temperature=0.4):
        prompts.append(user)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(outreach, "llm_text", fake_llm)
    draft = await outreach.build_rfq_draft("PG-2026-0001", SPEC, VENDOR)
    assert not leaks(draft["subject"] + draft["body"]) and "59,000" not in draft["body"]
    assert not leaks(prompts[0].split("Requirement:")[1])
    for kept in ("Business laptop", "500", "16GB", "Onsite warranty", "Bengaluru", "21 days"):
        assert kept in draft["body"]


async def test_a_clean_intro_is_used_as_written(monkeypatch):
    async def fake_llm(system, user, temperature=0.4):
        return "Acme's corporate desk in Bengaluru suits our order of 500 laptops."
    monkeypatch.setattr(outreach, "llm_text", fake_llm)
    assert "corporate desk" in (await outreach.build_rfq_draft("PG-2026-0001", SPEC, VENDOR))["body"]


def test_over_budget_quotes_are_still_flagged():
    quote = {"quote_status": "complete_quote", "unit_price": 64800, "currency": "INR", "specs_matched": True, "confidence_score": 1}
    assert any("Over budget" in r for r in assess_quote(quote, SPEC)[0])


def test_ordinary_requirements_are_not_mistaken_for_a_budget():
    for text in ("Delivery within 21 days", "Up to 3 years warranty", "At least 512 GB", "GST invoice required", "Max weight 1.5 kg"):
        assert not reveals_budget(text, SPEC), text
    assert "Storage: 512GB" in spec_summary({**SPEC, "target_budget_per_unit": 512, "specs": [{"name": "Storage", "value": "512GB"}]})
