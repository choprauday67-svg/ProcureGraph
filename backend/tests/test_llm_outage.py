"""Gemini being overloaded: wait and retry, then stop with a clear message and let the user continue from there."""
import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel
from sqlalchemy import select
from tenacity import wait_none

from app.agent import llm, runner
from app.agent.graph import compile_graph
from app.agent.nodes import discovery, intake, outreach
from app.agent.state import RFQSpec, VendorRankingList
from app.db.models import RFQ, Alert, SentThread, Vendor
from app.services import gmail_service
from app.services.search_service import Candidate

BUSY = llm.LLMUnavailable
ME, RFQ_ID = "buyer@corp.com", "PG-2026-AB12"


class Out(BaseModel):
    ok: bool


GeminiError = type("GoogleAPIError", (Exception,), {"__module__": "langchain_google_genai.chat_models"})


@pytest.fixture
def gemini(monkeypatch):
    """Fake models. Set `replies[model]` to a list of results or errors; the last one repeats."""
    replies, calls = {}, []

    class Fake:
        def __init__(self, model):
            self.model = model

        def with_structured_output(self, _cls):
            from langchain_core.runnables import RunnableLambda

            async def run(_messages):
                calls.append(self.model)
                todo = replies[self.model]
                r = todo.pop(0) if len(todo) > 1 else todo[0]
                if isinstance(r, Exception):
                    raise r
                return r
            return RunnableLambda(run)
    monkeypatch.setattr(llm, "_chat", lambda model, temperature: Fake(model))
    monkeypatch.setattr(llm, "_models", lambda: ["main", "backup"])
    monkeypatch.setattr(llm, "wait_exponential", lambda **k: wait_none())
    monkeypatch.setattr(llm, "wait_random", lambda *a: wait_none())
    return replies, calls


async def test_a_short_overload_is_waited_out(gemini):
    replies, calls = gemini
    down = GeminiError("503 UNAVAILABLE. high demand")
    replies.update(main=[down, down, Out(ok=True)], backup=[down])
    assert (await llm.structured(Out, "s", "u")).ok
    assert calls == ["main", "backup", "main", "backup", "main"]


async def test_the_backup_model_answers_when_the_main_one_is_down(gemini):
    replies, calls = gemini
    replies.update(main=[GeminiError("504 DEADLINE_EXCEEDED")], backup=[Out(ok=True)])
    assert (await llm.structured(Out, "s", "u")).ok and calls == ["main", "backup"]


async def test_a_long_overload_ends_in_a_readable_message(gemini):
    replies, calls = gemini
    replies.update(main=[GeminiError("503 UNAVAILABLE. {'error': {'code': 503}}")], backup=[GeminiError("504 timeout")])
    with pytest.raises(BUSY) as err:
        await llm.structured(Out, "s", "u")
    assert "press Retry" in str(err.value) and "{" not in str(err.value) and len(calls) == 8


async def test_other_errors_keep_their_own_message(gemini):
    replies, _ = gemini
    replies.update(main=[GeminiError("400 INVALID_ARGUMENT: bad key")], backup=[GeminiError("400 INVALID_ARGUMENT: bad key")])
    with pytest.raises(GeminiError, match="bad key"):
        await llm.structured(Out, "s", "u")


# ---------------------------------------------------------------- retrying a stopped request
@pytest.fixture
async def stopped(db, monkeypatch):
    """A request whose AI steps fail while `down` contains their name."""
    down, calls = {"intake"}, []
    spec = RFQSpec(item="Laptop", category="laptops", quantity=50, delivery_location="Bengaluru")

    async def fake_intake(cls, system, user):
        calls.append("intake")
        if "intake" in down:
            raise BUSY
        return spec

    async def fake_rank(cls, system, user):
        calls.append("rank")
        if "rank" in down:
            raise BUSY
        return VendorRankingList(vendors=[dict(domain="acme.com", company_name="Acme", is_b2b_supplier=True,
                                               bulk_fit_score=90, fit_reasoning="Sells laptops")])

    async def search(spec, exclude_domains=None):
        c = Candidate(domain="acme.com", website="https://acme.com")
        return [] if "acme.com" in (exclude_domains or ()) else [c]

    async def intro(*a, **k):
        return "Hello."

    async def send(to, subject, body, **kw):
        calls.append("send")
        if "gmail" in down:
            raise ConnectionError("Gmail hiccup")
        return gmail_service.SentResult("m1", "t1", "<m1@corp>")
    monkeypatch.setattr(intake, "structured", fake_intake)
    monkeypatch.setattr(discovery, "structured", fake_rank)
    monkeypatch.setattr(discovery, "search_candidates", search)
    monkeypatch.setattr(outreach, "llm_text", intro)
    monkeypatch.setattr(gmail_service, "send_message", send)
    monkeypatch.setattr(runner, "_graph", compile_graph(InMemorySaver()))
    async with db() as s:
        rfq = RFQ(id=RFQ_ID, user_id=ME, raw_prompt="50 laptops to Bengaluru", sandbox_redirect_email=ME, status="INTAKE")
        s.add(rfq)
        await s.flush()
        state = runner.initial_state(rfq)
    runner.start(RFQ_ID, state)
    await settle()
    return down, calls


async def settle():
    while tasks := [t for t in runner._tasks if not t.done()]:
        await asyncio.gather(*tasks)


async def load(db) -> RFQ:
    async with db() as s:
        return await s.get(RFQ, RFQ_ID)


async def test_retry_continues_from_the_step_that_failed(stopped, db):
    down, calls = stopped
    r = await load(db)
    assert r.status == "FAILED" and "press Retry" in r.error

    down.clear(), down.add("rank")
    assert await runner.retry_failed(RFQ_ID)
    await settle()
    r = await load(db)
    assert r.status == "FAILED" and r.rfq_spec["quantity"] == 50

    down.clear()
    assert await runner.retry_failed(RFQ_ID)
    await settle()
    r = await load(db)
    assert (r.status, r.error, await runner.paused_at(RFQ_ID)) == ("AWAITING_VENDOR_APPROVAL", None, "draft_and_send_rfqs")
    assert calls == ["intake", "intake", "rank", "rank"]  # finished steps are not repeated
    async with db() as s:
        assert len((await s.execute(select(Vendor))).scalars().all()) == 1
        assert not (await s.execute(select(SentThread))).scalars().all()  # and nothing is sent without approval
        assert all("{" not in a.message for a in (await s.execute(select(Alert))).scalars())


async def test_a_request_that_is_not_stopped_cannot_be_retried(stopped, db):
    down, calls = stopped
    down.clear()
    await runner.retry_failed(RFQ_ID)
    await settle()
    before = list(calls)
    assert not await runner.retry_failed(RFQ_ID)  # waiting for vendor approval: Retry must not send anything
    await settle()
    assert calls == before and (await load(db)).status == "AWAITING_VENDOR_APPROVAL"
