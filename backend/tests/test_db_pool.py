"""Connections are only pinged after sitting idle, and one that died while idle is replaced silently."""
import asyncpg
from sqlalchemy import text

from app.config import get_settings
from app.db import session as dbs


async def test_only_idle_connections_are_pinged_and_dead_ones_replaced(db, monkeypatch):
    pings = []
    dialect = dbs.get_engine().sync_engine.dialect
    real = dialect.do_ping
    monkeypatch.setattr(dialect, "do_ping", lambda c: (pings.append(1), real(c))[1])

    async def pid():
        async with dbs.session_scope() as s:
            return (await s.execute(text("select pg_backend_pid()"))).scalar()

    first = await pid()
    assert await pid() == first and not pings  # used a moment ago

    monkeypatch.setattr(dbs, "PING_AFTER_IDLE_SECONDS", 0)
    assert await pid() == first and pings  # idle but healthy: pinged and kept

    admin = await asyncpg.connect(get_settings().database_url)
    await admin.execute("select pg_terminate_backend($1::int)", first)
    await admin.close()
    assert await pid() != first  # no error reaches the caller
