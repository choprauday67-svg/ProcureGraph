"""Graph state and Pydantic schemas shared by nodes, services and the API."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, Optional, TypedDict

from pydantic import BaseModel, Field, field_validator

from app.services.costing import to_number

Status = Literal[
    "INTAKE",
    "NEEDS_CLARIFICATION",
    "DISCOVERING",
    "AWAITING_VENDOR_APPROVAL",
    "SENDING",
    "AWAITING_QUOTES",
    "EXCEPTION_REVIEW",
    "COMPLETED",
    "FAILED",
]

SourceFormat = Literal["unstructured_text", "json", "csv", "html_table", "pdf", "excel", "mixed"]
QuoteStatus = Literal["complete_quote", "partial_quote", "clarification_needed", "declined"]
ShippingStatus = Literal["charged", "included", "not_stated"]
TaxStatus = Literal["charged", "included", "exempt", "not_stated"]
LeadTimeUnit = Literal["days", "business_days", "weeks", "months"]


def _merge_dict(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


class ProcurementState(TypedDict, total=False):
    rfq_id: str
    user_id: str
    raw_prompt: str
    sandbox_redirect_email: Optional[str]
    rfq_spec: dict
    discovered_vendors: list[dict]
    approved_vendor_ids: list[str]
    email_drafts: Annotated[dict[str, dict], _merge_dict]
    sent_threads: Annotated[dict[str, dict], _merge_dict]
    inbound_replies: Annotated[list[dict], operator.add]
    normalized_quotes: Annotated[list[dict], operator.add]
    alerts: Annotated[list[dict], operator.add]
    exception_queue: list[dict]
    status: str
    # internal bookkeeping (not in the public spec)
    pending_inbound_ids: list[str]
    approved_followups: list[dict]
    evaluated_quote_ids: list[str]


# ---------------------------------------------------------------------------
# Structured-output schemas
# ---------------------------------------------------------------------------
class SpecItem(BaseModel):
    name: str = Field(description="Spec name, e.g. 'RAM'")
    value: str = Field(description="Required value, e.g. '16GB'")


class RFQSpec(BaseModel):
    """Normalized bulk purchase requirement."""

    item: str = Field(description="Canonical product name, e.g. 'Business laptop'")
    category: str = Field(description="Product category for supplier search, e.g. 'laptops / IT hardware'")
    quantity: int = Field(ge=1)
    unit: str = Field(default="units")
    specs: list[SpecItem] = Field(default_factory=list, description="Required technical specs")
    preferred_brands: list[str] = Field(default_factory=list)
    deadline_days: Optional[int] = Field(default=None, description="Days from today by which delivery is needed")
    target_budget_per_unit: Optional[float] = Field(default=None, description="Per-unit budget, numeric")
    currency: str = Field(default="INR", description="ISO 4217 code")
    delivery_location: Optional[str] = Field(default=None, description="City / region / country for delivery")
    additional_requirements: list[str] = Field(default_factory=list)
    clarifications_needed: list[str] = Field(
        default_factory=list,
        description="Questions to ask the buyer ONLY if a critical field (item, quantity, delivery location) is missing or ambiguous",
    )

    @field_validator("currency")
    @classmethod
    def _upper(cls, v: str) -> str:
        return (v or "INR").upper()[:3]


class DiscoveredVendor(BaseModel):
    vendor_id: str
    name: str
    website: Optional[str] = None
    domain: str
    contact_email: Optional[str] = None
    contact_source_url: Optional[str] = None
    bulk_fit_score: int = Field(ge=0, le=100)
    fit_reasoning: str
    source_urls: list[str] = Field(default_factory=list)


class VendorRanking(BaseModel):
    """LLM output for one candidate domain."""

    domain: str = Field(description="Exact domain from the candidate list")
    company_name: str
    is_b2b_supplier: bool = Field(description="True only for distributors, OEM sales desks, resellers or bulk/wholesale suppliers")
    bulk_fit_score: int = Field(ge=0, le=100)
    fit_reasoning: str = Field(description="One or two sentences")


class VendorRankingList(BaseModel):
    vendors: list[VendorRanking]


class EmailDraft(BaseModel):
    subject: str
    body: str


class NormalizedQuote(BaseModel):
    vendor_id: str
    vendor_name: str
    source_format: SourceFormat
    quote_status: QuoteStatus
    unit_price: Optional[float] = None
    currency: str = "INR"
    tax_rate_percent: Optional[float] = None
    shipping_cost: Optional[float] = None
    total_landed_cost: Optional[float] = None
    lead_time_days: Optional[int] = None
    warranty_terms: Optional[str] = None
    payment_terms: Optional[str] = None
    specs_matched: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    anomalies_or_notes: list[str] = Field(default_factory=list)
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0)
    # Cost breakdown, computed by services/costing.py
    quantity: Optional[int] = None
    quantity_matches: bool = True
    subtotal: Optional[float] = None
    tax_amount: Optional[float] = None
    tax_status: TaxStatus = "not_stated"
    shipping_status: ShippingStatus = "not_stated"
    incoterms: Optional[str] = None
    vendor_stated_total: Optional[float] = None
    currency_assumed: bool = False
    cost_flags: list[str] = Field(default_factory=list, description="Why no landed cost could be computed")
    discrepancies: list[str] = Field(default_factory=list, description="Numbers that contradict each other")
    # Trust checks, set by code
    sender_verified: bool = True
    injection_suspected: bool = False
    unverified_numbers: list[str] = Field(default_factory=list, description="Extracted values not found in the reply")
    extraction_failed: bool = False


class QuoteExtraction(BaseModel):
    """What the LLM is allowed to fill: facts copied from the reply, never a calculation.

    Identity and format fields are set by code, never by vendor text; so are all totals and rankings.
    """

    quote_status: QuoteStatus
    unit_price: Optional[float] = Field(default=None, description="Per-unit price before tax, numeric only")
    currency: Optional[str] = Field(default=None, description="ISO 4217 code if stated")
    tax_rate_percent: Optional[float] = Field(default=None, description="e.g. 18 for 18% GST")
    tax_amount: Optional[float] = Field(default=None, description="Total tax (GST/VAT) money amount, only if stated")
    tax_included_in_unit_price: Optional[bool] = None
    tax_status: Optional[TaxStatus] = Field(
        default=None,
        description="charged: tax is on top; included: price already contains tax; exempt: vendor says no tax "
        "applies; not_stated: the reply does not mention tax",
    )
    shipping_cost: Optional[float] = Field(default=None, description="Total shipping/freight for the whole order")
    shipping_status: Optional[ShippingStatus] = Field(
        default=None,
        description="charged: an amount is given; included: vendor explicitly says free or included; "
        "not_stated: the reply does not mention shipping",
    )
    subtotal: Optional[float] = Field(default=None, description="Vendor-stated goods total before tax and shipping")
    quoted_quantity: Optional[int] = Field(default=None, description="Quantity this price is for, only if stated")
    incoterms: Optional[str] = Field(default=None, description="Incoterm if stated, e.g. EXW, FOB, CIF, DDP")
    total_landed_cost: Optional[float] = Field(default=None, description="Vendor-stated grand total if present")
    lead_time_days: Optional[int] = Field(default=None, description="Only when the vendor states it in days")
    lead_time_value: Optional[float] = Field(default=None, description="The number as written, e.g. 3 for '3 weeks'")
    lead_time_unit: Optional[LeadTimeUnit] = None
    delivery_date: Optional[str] = Field(default=None, description="YYYY-MM-DD, only if a calendar date is stated")
    warranty_terms: Optional[str] = None
    payment_terms: Optional[str] = None
    specs_matched: bool = Field(description="True only if the offer meets every required spec")
    spec_deviations: list[str] = Field(default_factory=list)
    vendor_questions: list[str] = Field(default_factory=list, description="Questions the vendor asked the buyer")
    notes: list[str] = Field(default_factory=list)
    confidence_score: float = Field(ge=0.0, le=1.0)

    @field_validator(
        "unit_price", "subtotal", "tax_rate_percent", "tax_amount", "shipping_cost", "total_landed_cost",
        "lead_time_value", mode="before",
    )
    @classmethod
    def _numeric(cls, v):
        """Accept '₹52,000' as a number; anything that isn't one finite number becomes None, not an error."""
        return to_number(v)


class ExceptionItem(BaseModel):
    exception_id: str
    vendor_id: str
    vendor_name: str
    quote_index: int
    reasons: list[str]
    severity: Literal["warning", "critical"]
    followup_subject: str
    followup_body: str
    followup_id: Optional[str] = None
