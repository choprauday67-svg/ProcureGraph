"""Guest demo: sign-in, isolation, no outside calls, and the simulated replies running through the real pipeline."""
import base64
import json
from datetime import datetime, timedelta, timezone

import httpx
import itsdangerous
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select, update

from app import demo
from app.agent import llm, runner
from app.agent.graph import compile_graph
from app.api import demo as demo_api
from app.config import get_settings
from app.db.models import RFQ, Alert, FollowUp, InboundMessage, Quote, User
from app.demo import scenarios, workspace
from app.main import app
from app.services import gmail_service, search_service

REAL = "buyer@corp.com"


# ---------------------------------------------------------------- without a database
def test_only_our_own_demo_addresses_count_as_demo():
    assert demo.is_demo("demo@procuregraph.local") and demo.is_demo("demo+ab12@procuregraph.local")
    for other in (None, "", REAL, "demo@gmail.com", "demo+x@procuregraph.local.evil.com", "xdemo@procuregraph.local"):
        assert not demo.is_demo(other)


async def test_outside_services_refuse_demo_work(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("an outside service was called")
    monkeypatch.setattr(llm, "_chat", boom)
    monkeypatch.setattr(search_service, "AsyncTavilyClient", boom)
    monkeypatch.setattr(gmail_service, "build", boom)
    demo.enter("demo+a@procuregraph.local")
    try:
        with pytest.raises(demo.DemoModeBlocked):
            await llm.text("s", "u")
        with pytest.raises(demo.DemoModeBlocked):
            await llm.structured(scenarios.QuoteExtraction, "s", "u")
        with pytest.raises(demo.DemoModeBlocked):
            await search_service.search_candidates({"item": "x"})
        with pytest.raises(demo.DemoModeBlocked):
            await gmail_service._load_credentials("demo+a@procuregraph.local")
        sent = await gmail_service.send_message("anyone@real.com", "s", "b", owner="demo+a@procuregraph.local")
        assert sent.gmail_message_id.startswith("demo-sent-")
    finally:
        demo.enter(None)


def test_reply_order_follows_the_visitor():
    keys = lambda played, waiting: getattr(workspace.next_reply(set(played), set(waiting)), "key", None)  # noqa: E731
    assert keys([], []) == "sahyadri-v1"
    assert keys([], ["hoysala-compute"]) == "hoysala-v2"  # they answer the follow-up first
    assert keys(["deccan-v2", "injection", "hoysala-v2"], ["sahyadri-devices"]) == "sahyadri-v1"  # never v2 before v1
    assert keys([r.key for r in scenarios.SIMULATED], []) is None


def test_rate_limit():
    limit = demo_api.RateLimit(2, 60)
    limit.check("a"), limit.check("a"), limit.check("b")
    with pytest.raises(demo_api.HTTPException) as err:
        limit.check("a")
    assert err.value.status_code == 429


# ---------------------------------------------------------------- with a database
@pytest.fixture
async def visit(db, monkeypatch):
    """Returns a function that opens a new browser. Any outside call fails the test."""
    calls = []

    def boom(*a, **k):
        calls.append(a)
        raise AssertionError("an outside service was called")
    monkeypatch.setattr(llm, "_chat", boom)
    monkeypatch.setattr(search_service, "AsyncTavilyClient", boom)
    monkeypatch.setattr(gmail_service, "build", boom)
    monkeypatch.setattr(runner, "_graph", compile_graph(InMemorySaver()))
    for limiter in (demo_api.per_visitor, demo_api.everyone, demo_api.resets):
        limiter.calls.clear()
    browsers = []

    def browser(user=None):
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        if user:
            signer = itsdangerous.TimestampSigner(get_settings().session_secret)
            c.headers["Cookie"] = "pg_session=" + signer.sign(base64.b64encode(json.dumps({"user": user}).encode())).decode()
        browsers.append(c)
        return c
    yield browser
    for c in browsers:
        await c.aclose()
    demo.enter(None)
    assert not calls


async def start(c) -> str:
    r = await c.post("/api/auth/demo")
    assert r.status_code == 200, r.text
    return r.json()["rfq_id"]


async def detail(c, rfq_id) -> dict:
    r = await c.get(f"/api/rfqs/{rfq_id}")
    assert r.status_code == 200, r.text
    return r.json()


def latest(d: dict) -> dict:
    return {q["vendor_name"].split()[0]: q for q in d["quotes"] if q["is_latest"]}


async def settle():
    import asyncio
    while tasks := [t for t in runner._tasks if not t.done()]:
        await asyncio.gather(*tasks)


async def test_demo_sign_in_opens_a_finished_looking_workspace(visit):
    c = visit()
    rfq_id = await start(c)
    me = (await c.get("/api/auth/me")).json()
    assert me["email"] == "demo@procuregraph.local" and me["demo"] and not me["gmail"]["connected"]

    d = await detail(c, rfq_id)
    assert d["rfq_spec"]["quantity"] == 500 and d["rfq_spec"]["target_budget_per_unit"] == 60000
    assert len(d["vendors"]) == 5 and all(v["fit_reasoning"] for v in d["vendors"])
    assert len(d["sent_threads"]) == 4 and {t["to"] for t in d["sent_threads"]} == {"demo@procuregraph.local"}
    assert all("SANDBOX SAFE MODE" in t["body"] for t in d["sent_threads"])
    assert not any("60,000" in t["body"] or "budget" in t["body"].lower() for t in d["sent_threads"])
    assert {"vendors_approved", "rfqs_sent", "quote_parsed"} <= {a["event"] for a in d["audit"]}

    q = latest(d)
    a, b, late = q["Nilgiri"], q["Deccan"], q["Hoysala"]
    assert (a["source_format"], a["version"], a["is_best"], a["total_landed_cost"]) == ("pdf", 2, True, 53900 * 500 * 1.18 + 150000)
    assert [x["unit_price"] for x in d["quotes"] if x["vendor_id"] == a["vendor_id"]] == [56400, 53900]
    assert (b["source_format"], b["rank"], b["lead_time_days"], b["total_landed_cost"]) == ("excel", 2, 10, 54600 * 500 * 1.18 + 95000)
    assert (late["source_format"], late["lead_time_days"]) == ("unstructured_text", 28)
    assert not any(x["unverified_numbers"] or x["discrepancies"] for x in d["quotes"])  # figures match the sample files

    assert (d["status"], d["paused_at"]) == ("EXCEPTION_REVIEW", "exception_review")
    [f] = d["follow_ups"]
    assert f["status"] == "DRAFT" and "Over budget" in f["reasons"][0] and "28 days exceeds required 21" in f["reasons"][1]
    assert "60,000" not in f["body"]  # the draft never tells the vendor our budget


async def test_coming_back_keeps_the_workspace_and_reset_replaces_it(visit, db):
    c = visit()
    first = await start(c)
    assert await start(c) == first
    fresh = (await c.post("/api/demo/reset")).json()["rfq_id"]
    assert fresh != first and (await c.get(f"/api/rfqs/{first}")).status_code == 404
    assert [r["id"] for r in (await c.get("/api/rfqs")).json()] == [fresh]
    async with db() as s:
        assert (await s.execute(select(func.count()).select_from(User))).scalar() == 1


async def test_isolation_between_demo_and_real_users(visit, db):
    async with db() as s:
        s.add(User(email=REAL))
        await s.flush()
        s.add(RFQ(id="PG-2026-0001", user_id=REAL, raw_prompt="secret order", rfq_spec={}, status="COMPLETED"))
        s.add(Alert(user_email=REAL, level="info", kind="x", message="secret alert"))
    guest, other_guest, real = visit(), visit(), visit(REAL)
    mine, theirs = await start(guest), await start(other_guest)
    assert mine != theirs

    for c, not_theirs in ((guest, "PG-2026-0001"), (guest, theirs), (real, mine)):
        assert (await c.get(f"/api/rfqs/{not_theirs}")).status_code == 404
        assert (await c.post(f"/api/rfqs/{not_theirs}/complete")).status_code == 404
        assert not_theirs not in {r["id"] for r in (await c.get("/api/rfqs")).json()}
    assert "secret alert" not in (await guest.get("/api/alerts")).text
    assert (await real.get("/api/alerts")).json()[0]["message"] == "secret alert"
    for path in ("/api/demo/reset", "/api/demo/simulate-reply"):
        assert (await real.post(path)).status_code == 403
        assert (await visit().post(path)).status_code == 401


async def test_live_actions_are_closed_to_guests(visit):
    c = visit()
    rfq_id = await start(c)
    vendor = (await detail(c, rfq_id))["vendors"][0]["vendor_id"]
    draft = {"vendor_ids": [vendor]}
    for method, path, body in (
        ("POST", "/api/rfqs", {"prompt": "buy me 500 laptops please"}), ("DELETE", f"/api/rfqs/{rfq_id}", None),
        ("POST", f"/api/rfqs/{rfq_id}/preview-drafts", draft), ("POST", f"/api/rfqs/{rfq_id}/approve-vendors", draft),
        ("POST", f"/api/rfqs/{rfq_id}/vendors", {"name": "x", "contact_email": "a@b.com"}),
        ("PATCH", f"/api/rfqs/{rfq_id}/vendors/{vendor}", {"name": "x"}),
    ):
        r = await c.request(method, path, json=body)
        assert r.status_code == 403 and "demo workspace" in r.json()["detail"], path


async def test_simulated_replies_update_the_table_live(visit):
    c = visit()
    rfq_id = await start(c)

    async def play():
        r = await c.post("/api/demo/simulate-reply")
        assert r.status_code == 200, r.text
        return r.json(), await detail(c, rfq_id)

    out, d = await play()
    new = latest(d)["Sahyadri"]
    assert out["remaining"] == 4 and new["source_format"] == "html_table"
    assert new["total_landed_cost"] is None and new["cost_flags"] == ["Shipping not specified"] and new["rank"] is None

    _, d = await play()
    b = latest(d)["Deccan"]
    assert (b["version"], b["is_best"], b["total_landed_cost"]) == (2, True, 53200 * 500 * 1.18 + 95000)

    _, d = await play()
    fake = next(q for q in d["quotes"] if q["injection_suspected"])
    assert fake["rank"] is None and not fake["sender_verified"] and latest(d)["Deccan"]["is_best"]

    _, d = await play()
    assert latest(d)["Sahyadri"]["total_landed_cost"] == 54200 * 500 * 1.18 + 120000
    out, d = await play()
    c_ = latest(d)["Hoysala"]
    assert (c_["version"], c_["unit_price"], c_["lead_time_days"], c_["shipping_cost"]) == (2, 59200, 18, 180000)
    assert out["remaining"] == 0 and d["paused_at"] == "exception_review"  # still the visitor's decision
    assert len(latest(d)) == 5  # four vendors and the stranger, one row each
    assert (await c.post("/api/demo/simulate-reply")).status_code == 410


async def test_approving_the_follow_up_gets_an_answer_and_can_finish_the_request(visit, db):
    c = visit()
    rfq_id = await start(c)
    [f] = (await detail(c, rfq_id))["follow_ups"]
    r = await c.post(f"/api/rfqs/{rfq_id}/exceptions/resolve", json={"decisions": [{"followup_id": f["followup_id"], "action": "send"}]})
    assert r.status_code == 200
    await settle()
    d = await detail(c, rfq_id)
    assert (d["status"], d["paused_at"], d["follow_ups"][0]["status"]) == ("AWAITING_QUOTES", "await_quotes", "SENT")

    assert "Hoysala" in (await c.post("/api/demo/simulate-reply")).json()["from"]
    d = await detail(c, rfq_id)
    assert d["status"] == "AWAITING_QUOTES" and latest(d)["Hoysala"]["version"] == 2  # flags cleared, no new exception

    await c.post("/api/demo/simulate-reply")  # freight missing: the graph stops for review with a drafted question
    d = await detail(c, rfq_id)
    [ask] = [x for x in d["follow_ups"] if x["status"] == "DRAFT"]
    assert d["paused_at"] == "exception_review" and "shipping" in ask["reasons"][0]
    await c.post(f"/api/rfqs/{rfq_id}/exceptions/resolve", json={"decisions": [{"followup_id": ask["followup_id"], "action": "send"}]})
    await settle()
    await c.post("/api/demo/simulate-reply")
    d = await detail(c, rfq_id)
    assert d["status"] == "COMPLETED" and latest(d)["Sahyadri"]["rank"] is not None


async def test_old_workspaces_are_removed_and_real_users_are_not(visit, db, monkeypatch):
    old, new = visit(), visit()
    old_id, new_id = await start(old), await start(new)
    long_ago = datetime.now(timezone.utc) - timedelta(days=30)
    async with db() as s:
        owner = (await s.execute(select(RFQ.user_id).where(RFQ.id == old_id))).scalar_one()
        await s.execute(update(User).where(User.email == owner).values(last_login_at=long_ago))
        s.add(User(email=REAL, last_login_at=long_ago))
        await s.flush()
        s.add(RFQ(id="PG-2026-0001", user_id=REAL, raw_prompt="p", rfq_spec={}, status="COMPLETED"))
    assert await workspace.purge_workspaces() == 1
    async with db() as s:
        assert set((await s.execute(select(RFQ.id))).scalars()) == {new_id, "PG-2026-0001"}
        for model in (Quote, InboundMessage, FollowUp, Alert):
            assert not (await s.execute(select(func.count()).select_from(model).where(model.rfq_id == old_id))).scalar()
    assert (await old.get("/api/auth/me")).status_code == 401
    monkeypatch.setattr(workspace, "MAX_WORKSPACES", 0)  # over the cap: least recently used go, still only demo users
    assert await workspace.purge_workspaces() == 1
    async with db() as s:
        assert list((await s.execute(select(User.email))).scalars()) == [REAL]


async def test_demo_can_be_turned_off(visit, monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_enabled", False)
    assert (await visit().post("/api/auth/demo")).status_code == 404
