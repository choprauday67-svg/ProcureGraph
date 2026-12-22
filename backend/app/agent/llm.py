"""Gemini client factory and a structured-output helper."""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel
from tenacity import retry, retry_if_not_exception_type, stop_after_attempt, wait_exponential

from app import demo
from app.config import get_settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMNotConfigured(RuntimeError):
    pass


_RETRY = dict(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=10), reraise=True,
              retry=retry_if_not_exception_type(demo.DemoModeBlocked))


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
    """Primary model with automatic fallback (Gemini's larger tiers can time out under load)."""
    primary, *rest = [_chat(m, temperature) for m in _models()]
    return primary.with_fallbacks(rest) if rest else primary


@retry(**_RETRY)
async def structured(model_cls: type[T], system: str, user: str, temperature: float = 0.0) -> T:
    """Call Gemini and validate the response against `model_cls`. No tools are ever bound."""
    demo.forbid("Gemini")
    chains = [_chat(m, temperature).with_structured_output(model_cls) for m in _models()]
    chain = chains[0].with_fallbacks(chains[1:]) if len(chains) > 1 else chains[0]
    result = await chain.ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
    if result is None:
        raise ValueError(f"LLM returned no {model_cls.__name__}")
    if isinstance(result, dict):
        result = model_cls.model_validate(result)
    return result  # type: ignore[return-value]


@retry(**_RETRY)
async def text(system: str, user: str, temperature: float = 0.3) -> str:
    demo.forbid("Gemini")
    resp = await get_llm(temperature).ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
    content = resp.content
    if isinstance(content, list):
        content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return str(content).strip()
