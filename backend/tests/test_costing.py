"""Landed cost, currency, delivery dates and ranking: plain Python, no LLM."""
from datetime import date

import pytest

from app.agent.nodes.evaluator import assess_quote
from app.agent.nodes.parser import finalize_quote, require_evidence_for_zero
from app.agent.state import QuoteExtraction
from app.services.costing import (
    FxTable,
    compute_landed_cost,
    delivery_overrun_days,
    lead_time_in_days,
    normalize_currency,
    rank_quotes,
    to_number,
)

SPEC = {"item": "Laptop", "quantity": 500, "currency": "INR", "target_budget_per_unit": 55000, "deadline_days": 21}


def ext(**kw) -> QuoteExtraction:
    return QuoteExtraction(**{"quote_status": "complete_quote", "specs_matched": True, "confidence_score": 0.9, **kw})


def finalize(e, **kw):
    return finalize_quote(e, vendor_id="v", vendor_name="V", source_format="pdf", spec=SPEC, **kw)


@pytest.mark.parametrize("raw,expected", [
    ("₹52,000.00", 52000), ("Rs. 5,20,000", 520000), ("1.234,56", 1234.56), ("12,5", 12.5), ("1,234", 1234),
    ("10-12", None), ("free", None), (float("nan"), None), (float("inf"), None), (0, 0), (None, None),
])
def test_to_number(raw, expected):
    assert to_number(raw) == expected


# ---------------------------------------------------------------- unstated is not zero
@pytest.mark.parametrize("given,flags", [
    (dict(tax_rate_percent=18), ["Shipping not specified"]),
    (dict(shipping_cost=20000), ["Tax not specified"]),
    ({}, ["Shipping not specified", "Tax not specified"]),
])
def test_missing_shipping_or_tax_is_flagged_not_zero(given, flags):
    c = compute_landed_cost(quantity=500, unit_price=50000, **given)
    assert c.total_landed_cost is None and c.cost_flags == flags


def test_stated_total_does_not_hide_missing_shipping():
    q = finalize(ext(unit_price=50000, tax_rate_percent=18, total_landed_cost=29_500_000))
    assert q.total_landed_cost is None and q.vendor_stated_total == 29_500_000
    assert "Shipping not specified" in q.cost_flags and "shipping_cost" in q.missing_fields


def test_explicit_included_and_exempt_count_as_stated():
    c = compute_landed_cost(quantity=10, unit_price=100, tax_status="exempt", shipping_status="included")
    assert (c.total_landed_cost, c.shipping_cost, c.tax_amount, c.cost_flags) == (1000, 0, 0, [])
    assert (c.shipping_status, c.tax_status) == ("included", "exempt")


def test_zero_without_evidence_from_the_llm_is_not_stated():
    q = finalize(require_evidence_for_zero(ext(unit_price=50000, tax_rate_percent=0, shipping_cost=0)))
    assert q.total_landed_cost is None and q.shipping_cost is None and q.tax_rate_percent is None
    q = finalize(require_evidence_for_zero(
        ext(unit_price=50000, tax_rate_percent=18, shipping_cost=0, shipping_status="included")))
    assert q.total_landed_cost == 29_500_000


# ---------------------------------------------------------------- consistency
def test_subtotal_mismatch_is_flagged_and_needs_review():
    q = finalize(ext(unit_price=50000, subtotal=24_000_000, tax_rate_percent=18, shipping_cost=1))
    assert any("does not equal unit price x quantity" in d for d in q.discrepancies)
    assert any("does not equal unit price x quantity" in r for r in assess_quote(q.model_dump(), SPEC)[0])


def test_matching_subtotal_tax_amount_and_total_are_clean():
    c = compute_landed_cost(quantity=500, unit_price=50000, subtotal=25_000_000, tax_rate_percent=18,
                            tax_amount=4_500_000, shipping_cost=20000, stated_total=29_520_000)
    assert c.discrepancies == [] and c.total_landed_cost == 29_520_000 and c.subtotal == 25_000_000


def test_wrong_tax_amount_flagged_but_tax_on_freight_accepted():
    bad = compute_landed_cost(quantity=10, unit_price=1000, tax_rate_percent=18, tax_amount=900, shipping_cost=0)
    assert len(bad.discrepancies) == 1 and bad.total_landed_cost == 11800
    on_freight = compute_landed_cost(quantity=10, unit_price=1000, tax_rate_percent=18, tax_amount=1980, shipping_cost=1000)
    assert on_freight.discrepancies == [] and on_freight.total_landed_cost == 12980


def test_tax_amount_without_rate():
    c = compute_landed_cost(quantity=10, unit_price=1000, tax_amount=1800, shipping_cost=0)
    assert c.total_landed_cost == 11800 and c.tax_rate_percent == 18


def test_tax_inclusive_price_is_not_taxed_twice_or_rounded_per_unit():
    c = compute_landed_cost(quantity=500, unit_price=53999, tax_rate_percent=18, tax_status="included", shipping_cost=0)
    assert c.total_landed_cost == 53999 * 500


def test_incoterms():
    assert compute_landed_cost(quantity=1, unit_price=10, tax_rate_percent=0, incoterm="DDP").shipping_cost == 0
    fob = compute_landed_cost(quantity=1, unit_price=10, tax_rate_percent=0, incoterm="FOB")
    assert fob.total_landed_cost is None and "Shipping not specified" in fob.cost_flags
    assert compute_landed_cost(quantity=1, unit_price=10, incoterm="EXW", shipping_status="included").discrepancies
    assert finalize(ext(unit_price=1, incoterms="FOB Shenzhen")).incoterms == "FOB"


def test_negative_and_implausible_values_are_rejected():
    c = compute_landed_cost(quantity=1, unit_price=-5, tax_rate_percent=1800, shipping_cost=0)
    assert c.total_landed_cost is None and len(c.discrepancies) == 2


# ---------------------------------------------------------------- currency
def test_currency_names_and_symbols():
    assert [normalize_currency(c) for c in ("₹", "Rs.", "us$", "eur", "Rupees", "???", None)] == [
        "INR", "INR", "USD", "EUR", "INR", None, None]


def test_bad_fx_config_fails_loudly():
    with pytest.raises(ValueError):
        FxTable.parse("INR", "USD=abc")


def _q(qid, total, cur="INR", **kw):
    return {"quote_id": qid, "total_landed_cost": total, "currency": cur, "quote_status": "complete_quote",
            "specs_matched": True, "cost_flags": [], "is_latest": True, **kw}


def test_foreign_currency_is_never_compared_raw():
    quotes = [_q("usd", 300_000, "USD"), _q("inr", 24_000_000)]
    ranked = {q["quote_id"]: q for q in rank_quotes(quotes, "INR", FxTable())}
    assert ranked["inr"]["is_best"] and ranked["usd"]["rank"] is None
    assert "no exchange rate" in ranked["usd"]["not_comparable_reason"]

    ranked = {q["quote_id"]: q for q in rank_quotes(quotes, "INR", FxTable.parse("INR", "USD=78"))}
    assert ranked["usd"]["total_in_base_currency"] == 23_400_000 and ranked["usd"]["is_best"]
    assert FxTable.parse("INR", "USD=80,EUR=100").rate("EUR", "USD") == 1.25


def test_budget_is_checked_in_the_budget_currency():
    fx = FxTable.parse("INR", "USD=80")
    q = {"quote_status": "complete_quote", "unit_price": 750, "currency": "USD", "specs_matched": True, "confidence_score": 1}
    assert any("Over budget" in r for r in assess_quote(q, SPEC, fx=fx)[0])
    assert assess_quote({**q, "unit_price": 600}, SPEC, fx=fx)[0] == []


def test_ranking_leaves_out_what_is_not_comparable():
    quotes = [
        _q("old", 1, is_latest=False), _q("few", 2, quantity_matches=False, quantity=100),
        _q("stranger", 3, sender_verified=False), _q("declined", 4, quote_status="declined"),
        _q("no_total", None, cost_flags=["Tax not specified"]), _q("off_spec", 5, specs_matched=False),
        _q("good", 6), _q("dearer", 7),
    ]
    ranked = {q["quote_id"]: q for q in rank_quotes(quotes, "INR", FxTable())}
    assert {k: v["rank"] for k, v in ranked.items() if v["rank"]} == {"off_spec": 1, "good": 2, "dearer": 3}
    assert [k for k, v in ranked.items() if v["is_best"]] == ["good"]


def test_revision_in_another_currency_does_not_inherit_old_money():
    prev = {"unit_price": 50000, "currency": "INR", "quantity": 500, "tax_rate_percent": 18, "shipping_cost": 25000,
            "lead_time_days": 10, "warranty_terms": "1y", "payment_terms": "Net 30"}
    q = finalize(ext(unit_price=600, currency="USD"), previous=prev)
    assert q.shipping_cost is None and q.total_landed_cost is None and q.lead_time_days == 10


# ---------------------------------------------------------------- dates
def test_lead_time_and_dates_are_computed_by_code():
    assert lead_time_in_days(value=3, unit="weeks") == (21, None)
    assert lead_time_in_days(value=10, unit="business_days")[0] == 14
    assert lead_time_in_days(delivery_date="2027-01-15", quoted_on=date(2026, 12, 22))[0] == 24
    assert lead_time_in_days(delivery_date="2026-12-01", quoted_on=date(2026, 12, 22))[0] is None
    assert delivery_overrun_days(needed_by=date(2027, 1, 12), quoted_on=date(2027, 1, 5), lead_time_days=10) == 3


def test_quote_that_arrives_late_misses_the_date_even_with_a_short_lead_time():
    q = {"quote_status": "complete_quote", "lead_time_days": 14, "confidence_score": 1}
    assert assess_quote(q, SPEC, needed_by=date(2027, 1, 12), quoted_on=date(2026, 12, 22))[0] == []
    reasons, severity = assess_quote(q, SPEC, needed_by=date(2027, 1, 12), quoted_on=date(2027, 1, 5))
    assert "7 day(s) after" in reasons[0] and severity == "critical"
