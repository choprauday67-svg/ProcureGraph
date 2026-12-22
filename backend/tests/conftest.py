"""Fixtures for the database tests.

They need a throwaway PostgreSQL, because they exercise row locks, partial unique indexes and JSONB:

    docker run -d --name pg-test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=procuregraph_test \
        -p 127.0.0.1:55432:5432 postgres:17
    TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/procuregraph_test

Without TEST_DATABASE_URL they are skipped. The real DATABASE_URL is never used: tables are emptied.
"""
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import text

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def migrated_db() -> str:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set (see tests/conftest.py)")
    if urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"} or "test" not in urlsplit(url).path:
        pytest.exit("TEST_DATABASE_URL must be a local database with 'test' in its name: its tables are emptied", 1)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True,
                   env={**os.environ, "DATABASE_URL": url}, capture_output=True)
    return url


@pytest.fixture
async def db(migrated_db, monkeypatch):
    from app.config import get_settings
    from app.db import session as db_session

    monkeypatch.setattr(get_settings(), "database_url", migrated_db)
    monkeypatch.setattr(db_session, "_engine", None)
    async with db_session.session_scope() as s:
        await s.execute(text("TRUNCATE users, oauth_tokens, rfqs, capture_failures, alerts, audit_events CASCADE"))
    yield db_session.session_scope
    await db_session.close_db()
