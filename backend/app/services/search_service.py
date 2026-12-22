"""Live B2B vendor discovery via Tavily + contact-email extraction from real pages.

Nothing here is seeded: every candidate comes from a live search result, and every email is one that
appears verbatim on a fetched page. If no email is found, contact_email stays None.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlsplit

import httpx
import tldextract
from tavily import AsyncTavilyClient

from app import demo
from app.config import get_settings

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,24})(?![\w-])")
MAILTO_RE = re.compile(r"mailto:([^\"'?>\s]+)", re.I)

# Marketplaces, social, news, reference and review sites are not suppliers you can RFQ directly.
BLOCKED_DOMAINS = {
    "amazon", "flipkart", "ebay", "alibaba", "aliexpress", "indiamart", "tradeindia", "justdial",
    "exportersindia", "made-in-china", "walmart", "bestbuy", "newegg", "etsy", "snapdeal", "meesho",
    "jiomart", "croma", "reliancedigital",
    "facebook", "linkedin", "twitter", "x", "instagram", "youtube", "reddit", "quora", "pinterest",
    "medium", "wikipedia", "glassdoor", "ambitionbox", "naukri", "indeed", "crunchbase", "zaubacorp",
    "tofler", "bloomberg", "reuters", "economictimes", "indiatimes", "livemint", "moneycontrol",
    "businesstoday", "thehindu", "ndtv", "gadgets360", "techradar", "pcmag", "cnet", "theverge",
    "tomsguide", "tomshardware", "91mobiles", "smartprix", "pricebaba", "g2", "capterra",
    "trustpilot", "yelp", "google", "bing", "blogspot", "wordpress", "scribd", "slideshare",
}
BAD_EMAIL_PARTS = (
    "example.", "sentry", "wixpress", "@2x", ".png", ".jpg", ".gif", ".webp", ".svg", "noreply",
    "no-reply", "donotreply", "privacy@", "abuse@", "webmaster@", "postmaster@", "careers@",
    "jobs@", "hr@", "recruit", "domain.com", "email.com", "yourcompany", "u003e",
)
PREFERRED_LOCALPARTS = (
    "sales", "b2b", "enterprise", "corporate", "bulk", "business", "wholesale", "orders", "order",
    "quote", "quotes", "rfq", "procurement", "inquiry", "enquiry", "enquiries", "info", "contact",
)
CONTACT_PATHS = ("/contact", "/contact-us", "/contactus", "/enquiry", "/business", "/corporate-sales")
USER_AGENT = "Mozilla/5.0 (compatible; ProcureGraphBot/1.0; B2B RFQ discovery)"


@dataclass
class Candidate:
    domain: str
    website: str
    titles: list[str] = field(default_factory=list)
    snippets: list[str] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    raw_text: str = ""
    emails: list[tuple[str, str]] = field(default_factory=list)  # (email, source_url)
    best_score: float = 0.0

    @property
    def best_email(self) -> tuple[Optional[str], Optional[str]]:
        if not self.emails:
            return None, None
        own = [e for e in self.emails if registered_domain(e[0].split("@")[1]) == self.domain]
        pool = own or self.emails

        def rank(item: tuple[str, str]) -> int:
            local = item[0].split("@")[0].lower()
            for i, p in enumerate(PREFERRED_LOCALPARTS):
                if p in local:
                    return i
            return len(PREFERRED_LOCALPARTS)

        email, src = sorted(pool, key=rank)[0]
        return email, src


_extract = tldextract.TLDExtract(suffix_list_urls=())  # offline snapshot, no network fetch


def registered_domain(host_or_url: str) -> str:
    host = urlsplit(host_or_url).hostname if "://" in host_or_url else host_or_url
    ext = _extract(host or "")
    if not ext.domain:
        return (host or "").lower()
    return f"{ext.domain}.{ext.suffix}".lower() if ext.suffix else ext.domain.lower()


def is_blocked(domain: str) -> bool:
    name = _extract(domain).domain.lower()
    return name in BLOCKED_DOMAINS


def extract_emails(text: str) -> list[str]:
    found = set(m.group(1) for m in EMAIL_RE.finditer(text or ""))
    found |= set(m.group(1) for m in MAILTO_RE.finditer(text or ""))
    clean = []
    for e in found:
        e = e.strip().strip(".").lower()
        if "@" not in e or any(b in e for b in BAD_EMAIL_PARTS):
            continue
        if len(e) > 254:
            continue
        clean.append(e)
    return sorted(set(clean))


def build_queries(spec: dict) -> list[str]:
    item = spec.get("item") or ""
    category = spec.get("category") or item
    qty = spec.get("quantity")
    loc = spec.get("delivery_location") or ""
    brands = spec.get("preferred_brands") or []
    spec_bits = " ".join(f"{s.get('value')}" for s in (spec.get("specs") or [])[:3] if isinstance(s, dict))

    queries = [
        f"authorized {item} distributor bulk corporate orders {loc}".strip(),
        f"{category} wholesale supplier B2B bulk quote {loc}".strip(),
        f"{item} {spec_bits} enterprise reseller request for quotation {loc}".strip(),
    ]
    for b in brands[:2]:
        queries.append(f"{b} {item} enterprise sales B2B partner {loc}".strip())
    if qty and int(qty) >= 100:
        queries.append(f"{item} bulk supplier {qty} units corporate procurement {loc}".strip())
    return list(dict.fromkeys(q for q in queries if q))[:5]


class SearchNotConfigured(RuntimeError):
    pass


async def search_candidates(spec: dict, exclude_domains: set[str] | None = None) -> list[Candidate]:
    demo.forbid("Web search")
    settings = get_settings()
    if not settings.tavily_api_key:
        raise SearchNotConfigured("TAVILY_API_KEY is not configured")
    client = AsyncTavilyClient(api_key=settings.tavily_api_key)
    exclude_domains = {d.lower() for d in (exclude_domains or set())}
    country = _tavily_country(spec.get("delivery_location"))

    async def run(q: str) -> list[dict]:
        try:
            kwargs = dict(
                query=q,
                search_depth="advanced",
                max_results=10,
                include_raw_content="text",
                topic="general",
            )
            if country:
                kwargs["country"] = country
            resp = await client.search(**kwargs)
            return resp.get("results", [])
        except Exception as exc:
            log.warning("Tavily query failed (%s): %s", q, exc)
            return []

    results_lists = await asyncio.gather(*(run(q) for q in build_queries(spec)))

    by_domain: dict[str, Candidate] = {}
    for results in results_lists:
        for r in results:
            url = r.get("url") or ""
            if not url.startswith("http"):
                continue
            dom = registered_domain(url)
            if not dom or is_blocked(dom) or dom in exclude_domains:
                continue
            parts = urlsplit(url)
            c = by_domain.setdefault(dom, Candidate(domain=dom, website=f"{parts.scheme}://{parts.hostname}"))
            if r.get("title"):
                c.titles.append(r["title"][:200])
            if r.get("content"):
                c.snippets.append(r["content"][:600])
            c.source_urls.append(url)
            raw = r.get("raw_content") or ""
            if raw and len(c.raw_text) < 20000:
                c.raw_text += "\n" + raw[:20000]
            for e in extract_emails(raw + " " + (r.get("content") or "")):
                c.emails.append((e, url))
            c.best_score = max(c.best_score, float(r.get("score") or 0))

    candidates = sorted(by_domain.values(), key=lambda c: (-len(c.source_urls), -c.best_score))
    candidates = candidates[: max(settings.max_vendors * 2, 12)]
    await enrich_contacts([c for c in candidates if not c.emails])
    return candidates


async def enrich_contacts(candidates: list[Candidate]) -> None:
    """Fetch a few contact pages per site to find a real published email."""
    if not candidates:
        return
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(6.0), follow_redirects=True, headers={"User-Agent": USER_AGENT}
    ) as client:

        async def fetch(url: str) -> str:
            try:
                async with sem:
                    r = await client.get(url)
                if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
                    return ""
                return r.text[:400_000]
            except Exception:
                return ""

        async def one(c: Candidate) -> None:
            for path in ("",) + CONTACT_PATHS:
                url = urljoin(c.website + "/", path.lstrip("/"))
                html = await fetch(url)
                emails = extract_emails(html)
                if emails:
                    c.emails.extend((e, url) for e in emails)
                    return

        await asyncio.gather(*(one(c) for c in candidates))


_COUNTRIES = {
    "india": "india", "united states": "united states", "usa": "united states", "us": "united states",
    "united kingdom": "united kingdom", "uk": "united kingdom", "germany": "germany",
    "france": "france", "canada": "canada", "australia": "australia", "singapore": "singapore",
    "uae": "united arab emirates", "dubai": "united arab emirates", "japan": "japan",
}
_INDIAN_CITIES = (
    "mumbai", "delhi", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "kolkata",
    "ahmedabad", "noida", "gurgaon", "gurugram", "jaipur", "kochi", "chandigarh", "lucknow",
)


def _tavily_country(location: Optional[str]) -> Optional[str]:
    if not location:
        return None
    loc = location.lower()
    if any(c in loc for c in _INDIAN_CITIES):
        return "india"
    for k, v in _COUNTRIES.items():
        if re.search(rf"\b{re.escape(k)}\b", loc):
            return v
    return None
