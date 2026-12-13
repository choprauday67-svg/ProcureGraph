"""discover_vendors: live web search -> ranked, deduplicated B2B vendor list (zero seeded data)."""
from __future__ import annotations

import logging

from sqlalchemy import select

from app.agent.common import UNTRUSTED_SYSTEM_RULES, set_status, spec_summary, wrap_untrusted
from app.agent.llm import structured
from app.agent.state import ProcurementState, VendorRankingList
from app.config import get_settings
from app.db.models import Vendor
from app.db.session import session_scope
from app.services import alert_service
from app.services.search_service import search_candidates

log = logging.getLogger(__name__)

SYSTEM = f"""You evaluate web search results to find companies that can fulfil a B2B bulk purchase.

{UNTRUSTED_SYSTEM_RULES}
For each candidate domain decide:
- is_b2b_supplier: true only for authorized distributors, OEM enterprise/corporate sales desks, system
  integrators/resellers, or wholesale/bulk suppliers that sell the requested product category. False for
  news, blogs, comparison sites, marketplaces, job boards, directories, or unrelated companies.
- company_name: the real company name as shown in the content.
- bulk_fit_score (0-100): ability to supply the requested quantity and specs to the delivery location.
  Weigh: sells this category, bulk/corporate focus, authorized/OEM relationship, local presence, evidence of scale.
- fit_reasoning: 1-2 factual sentences citing evidence from the content.
Return one entry per candidate domain, using the exact domain string given.
"""


async def discover_vendors(state: ProcurementState) -> dict:
    rfq_id = state["rfq_id"]
    spec = state["rfq_spec"]
    await set_status(rfq_id, "DISCOVERING")

    async with session_scope() as s:
        seen = set((await s.execute(select(Vendor.domain).where(Vendor.rfq_id == rfq_id))).scalars())

    candidates = await search_candidates(spec, exclude_domains=seen)
    if not candidates:
        await set_status(rfq_id, "AWAITING_VENDOR_APPROVAL")
        await alert_service.emit(
            "Live search returned no supplier candidates. Add vendors manually.",
            rfq_id=rfq_id, level="warning", kind="discovery_empty",
        )
        return {"discovered_vendors": state.get("discovered_vendors", []), "status": "AWAITING_VENDOR_APPROVAL"}

    blocks = []
    for c in candidates:
        body = "\n".join(c.titles[:3]) + "\n" + "\n".join(c.snippets[:3]) + "\n" + c.raw_text[:1500]
        blocks.append(f"### Candidate domain: {c.domain}\n{wrap_untrusted(body, 'untrusted_web_content', 3500)}")
    user = f"Buyer requirement:\n{spec_summary(spec)}\n\nCandidates:\n\n" + "\n\n".join(blocks)
    ranking = await structured(VendorRankingList, SYSTEM, user)

    by_domain = {c.domain: c for c in candidates}
    max_vendors = get_settings().max_vendors
    ranked = []
    for r in ranking.vendors:
        c = by_domain.get(r.domain.strip().lower())
        if c is None or not r.is_b2b_supplier:  # drop hallucinated or non-supplier domains
            continue
        ranked.append((r, c))
    ranked.sort(key=lambda rc: -rc[0].bulk_fit_score)
    ranked = ranked[:max_vendors]

    vendors: list[dict] = []
    async with session_scope() as s:
        for r, c in ranked:
            email, email_src = c.best_email  # only emails that literally appear on fetched pages
            v = Vendor(
                rfq_id=rfq_id,
                name=r.company_name[:300],
                website=c.website,
                domain=c.domain,
                contact_email=email,
                contact_source_url=email_src or (c.source_urls[0] if c.source_urls else None),
                bulk_fit_score=r.bulk_fit_score,
                fit_reasoning=r.fit_reasoning,
                source_urls=c.source_urls[:5],
            )
            s.add(v)
            await s.flush()
            vendors.append(
                {
                    "vendor_id": v.id,
                    "name": v.name,
                    "website": v.website,
                    "domain": v.domain,
                    "contact_email": v.contact_email,
                    "contact_source_url": v.contact_source_url,
                    "bulk_fit_score": v.bulk_fit_score,
                    "fit_reasoning": v.fit_reasoning,
                    "source_urls": v.source_urls,
                }
            )

    await set_status(rfq_id, "AWAITING_VENDOR_APPROVAL")
    with_email = sum(1 for v in vendors if v["contact_email"])
    await alert_service.emit(
        f"Discovered {len(vendors)} vendors ({with_email} with a published contact email). Review and approve.",
        rfq_id=rfq_id, level="warning", kind="checkpoint_vendor_approval",
    )
    return {
        "discovered_vendors": (state.get("discovered_vendors") or []) + vendors,
        "status": "AWAITING_VENDOR_APPROVAL",
    }
