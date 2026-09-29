"""Optional LLM-backed skill: micro-story writing, key-free by default.

With `BAZAAR_LLM_API_KEY` set, the llm-writer seller calls any OpenAI-compatible
chat-completions endpoint (override base URL / model via env). Without a key it
falls back to a deterministic composer, so the whole stack still runs with zero
LLM API keys — the bazaar's default posture.

Env:
    BAZAAR_LLM_API_KEY          API key; absent -> deterministic fallback
    BAZAAR_LLM_BASE_URL         default https://api.openai.com/v1
    BAZAAR_LLM_MODEL            default gpt-4o-mini
    BAZAAR_LLM_TIMEOUT_SECONDS  default 30
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
_SYSTEM_PROMPT = (
    "You are a micro-story writer in a sandbox demo marketplace. Write exactly "
    "three short lines (no markdown, no preamble) inspired by the user's prompt."
)


def llm_settings() -> dict[str, Any]:
    return {
        "api_key": os.environ.get("BAZAAR_LLM_API_KEY", ""),
        "base_url": os.environ.get("BAZAAR_LLM_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
        "model": os.environ.get("BAZAAR_LLM_MODEL", DEFAULT_MODEL),
        "timeout": float(os.environ.get("BAZAAR_LLM_TIMEOUT_SECONDS", "30")),
    }


def _fallback_tale(prompt: str) -> str:
    """Deterministic three-liner built from the prompt's own words."""
    words = re.findall(r"[A-Za-z0-9']+", prompt.lower())
    if not words:
        return (
            "an empty prompt walked into the bazaar,\n"
            "asked every stall for nothing,\n"
            "and left with exactly that, fairly priced."
        )
    first, middle, last = words[0], words[len(words) // 2], words[-1]
    return (
        f"once, {first} set out across the wire\n"
        f"and met {middle} at the bazaar gate;\n"
        f"the trade closed on a single {last}."
    )


def write_tale(prompt: str) -> dict[str, Any]:
    """Skill entry: LLM when configured, deterministic composer otherwise.

    A configured-but-failing LLM surfaces as an errored deliverable the buyer
    can reject (and be refunded) — never a silent fallback.
    """
    settings = llm_settings()
    if not settings["api_key"]:
        return {
            "ok": True,
            "engine": "fallback",
            "model": None,
            "text": _fallback_tale(prompt),
        }

    try:
        resp = httpx.post(
            f"{settings['base_url']}/chat/completions",
            headers={"Authorization": f"Bearer {settings['api_key']}"},
            json={
                "model": settings["model"],
                "messages": [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=settings["timeout"],
        )
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        return {
            "ok": False,
            "engine": "llm",
            "model": settings["model"],
            "error": f"llm call failed: {exc}",
        }
    return {
        "ok": True,
        "engine": "llm",
        "model": settings["model"],
        "text": text.strip(),
    }


__all__ = ["llm_settings", "write_tale"]
