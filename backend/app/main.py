"""ProcureGraph FastAPI app: CORS, lifespan (DB, LangGraph checkpointer, Gmail listener), routes."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agent import runner
from app.api import alerts, auth, rfqs
from app.config import get_settings
from app.db.session import close_db, open_checkpointer, ping_db
from app.services import gmail_listener, gmail_service

settings = get_settings()
logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("procuregraph")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.checkpointer_ok = False
    stop = asyncio.Event()
    listener_task = None
    try:
        await open_checkpointer()
        app.state.checkpointer_ok = True
        runner.get_graph()
        listener_task = asyncio.create_task(gmail_listener.run_forever(stop))
    except Exception as exc:  # keep the API up so /api/health can explain what's wrong
        log.exception("Startup incomplete: %s", exc)
        app.state.startup_error = str(exc)
    yield
    stop.set()
    if listener_task:
        await asyncio.wait([listener_task], timeout=5)
    await runner.shutdown()
    await close_db()


app = FastAPI(title="ProcureGraph", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url, "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth.router)
app.include_router(rfqs.router)
app.include_router(alerts.router)


@app.get("/api/health")
async def health():
    s = get_settings()
    db_ok = await ping_db() if s.database_url else False
    try:
        gmail = await gmail_service.connection_status() if db_ok else {"connected": False}
    except Exception as exc:
        gmail = {"connected": False, "error": str(exc)}
    return {
        "status": "ok" if db_ok and app.state.checkpointer_ok else "degraded",
        "database": db_ok,
        "checkpointer": app.state.checkpointer_ok,
        "startup_error": getattr(app.state, "startup_error", None),
        "gmail": gmail,
        "listener": gmail_listener.listener_status(),
        "config": {
            "gemini": bool(s.gemini_api_key),
            "gemini_model": s.gemini_model,
            "tavily": bool(s.tavily_api_key),
            "google_oauth": s.gmail_configured,
            "encryption": bool(s.encryption_key),
            "sandbox_only": s.sandbox_only,
        },
    }
