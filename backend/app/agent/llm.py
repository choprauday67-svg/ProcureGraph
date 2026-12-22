"""Gemini client factory and a structured-output helper."""
from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Awaitable, Callable, TypeVar

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel
from tenacity import AsyncRetrying, retry_if_not_exception_type, stop_after_attempt, wait_exponential, wait_random

from app import demo
from app.config import get_settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")


class LLMNotConfigured(RuntimeError):
    pass


class LLMUnavailable(RuntimeError):
    """Gemini stayed overloaded or unreachable through every retry. The message is shown to the user."""

    def __init__(self) -> None:
        super().__init__("Gemini, the AI service we use, is overloaded or not responding right now. "
                         "Nothing is lost: wait a minute, then press Retry.")


_TEMPORARY = re.compile(r"\b(?:429|500|502|503|504)\b|UNAVAILABLE|DEADLINE_EXCEEDED|RESOURCE_EXHAUSTED|timed? ?out|connect", re.I)


def _is_temporary(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, httpx.TransportError)) or (
        type(exc).__module__.startswith(("langchain_google_genai", "google.")) and bool(_TEMPORARY.search(str(exc))))


def _retrying(attempts: int) -> AsyncRetrying:
    """Each attempt already tries both models. Overloads last seconds to minutes, so the waits grow: about 3, 6, 12 s."""
    return AsyncRetrying(stop=stop_after_attempt(attempts), wait=wait_exponential(multiplier=3, max=20) + wait_random(0, 2),
                         retry=retry_if_not_exception_type((demo.DemoModeBlocked, LLMNotConfigured)), reraise=True)


async def _ask(call: Callable[[], Awaitable[R]], attempts: int) -> R:
    demo.forbid("Gemini")
    try:
        return await _retrying(attempts)(call)
    except Exception as exc:
        if _is_temporary(exc):
            raise LLMUnavailable from exc
        raise


@lru_cache
def _chat(model: str, temperature: float) -> ChatGoogleGenerativeAI:
    s = get_settings()
    if not s.gemini_api_key:
        raise LLMNotConfigured("GEMINI_API_KEY is not configured")
    return ChatGoogleGenerativeAI(
        model=model,
        google_api_key=s.gemini_api_key,
        temperature=temperature,
        timeout=s.gemini_timeout_seconds,
        max_retries=1,
    )


def _models() -> list[str]:
    s = get_settings()
    return list(dict.fromkeys(m for m in (s.gemini_model, s.gemini_fallback_model) if m))


def get_llm(temperature: float = 0.0):
    """Primary model with automatic fallback (a model of another generation, so one overload rarely hits both)."""
    primary, *rest = [_chat(m, temperature) for m in _models()]
    return primary.with_fallbacks(rest) if rest else primary


async def structured(model_cls: type[T], system: str, user: str, temperature: float = 0.0) -> T:
    """Call Gemini and validate the response against `model_cls`. No tools are ever bound."""
    async def call() -> T:
        chains = [_chat(m, temperature).with_structured_output(model_cls) for m in _models()]
        chain = chains[0].with_fallbacks(chains[1:]) if len(chains) > 1 else chains[0]
        result = await chain.ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
        if result is None:
            raise ValueError(f"LLM returned no {model_cls.__name__}")
        return model_cls.model_validate(result) if isinstance(result, dict) else result  # type: ignore[return-value]

    return await _ask(call, attempts=4)


async def text(system: str, user: str, temperature: float = 0.3) -> str:
    """Free text. Every caller has a template to fall back on, so this gives up sooner than `structured`."""
    async def call() -> str:
        resp = await get_llm(temperature).ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
        content = resp.content
        if isinstance(content, list):
            content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
        return str(content).strip()

    return await _ask(call, attempts=2)
