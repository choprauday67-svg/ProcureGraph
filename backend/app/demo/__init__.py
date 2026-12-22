"""Guest demo: who counts as a demo user, and the switch that blocks outside services for them.

This module must stay import-light: the Gmail, Gemini and Tavily wrappers all import it to refuse demo work
at the only places those calls leave the app.
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Optional

DEMO_EMAIL = "demo@procuregraph.local"  # what the visitor sees; .local can never be a Google account
_DEMO_RE = re.compile(r"^demo(\+[0-9a-z]+)?@procuregraph\.local$")
DEMO_LIKE = "demo+%@procuregraph.local"  # SQL LIKE pattern for visitor workspaces

_in_demo: ContextVar[bool] = ContextVar("in_demo", default=False)


class DemoModeBlocked(RuntimeError):
    """A demo workspace tried to reach Gmail, Gemini or Tavily."""


def is_demo(user: Optional[str]) -> bool:
    return bool(user and _DEMO_RE.match(user))


def enter(user: Optional[str]) -> None:
    """Mark the current request or graph run. Tasks started from it inherit the mark."""
    _in_demo.set(is_demo(user))


def in_demo() -> bool:
    return _in_demo.get()


def forbid(service: str) -> None:
    if _in_demo.get():
        raise DemoModeBlocked(f"{service} is off in the demo workspace")
