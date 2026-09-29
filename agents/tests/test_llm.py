"""The optional LLM-backed skill: key-free fallback, LLM when configured."""

from __future__ import annotations

import httpx
import pytest

from bazaar_agents import llm as llm_mod
from bazaar_agents.skills import SELLER_BY_KEY, run_skill


def test_no_key_uses_deterministic_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BAZAAR_LLM_API_KEY", raising=False)
    result = write_tale_result("the fox trades at the bazaar")
    assert result["ok"] is True
    assert result["engine"] == "fallback"
    # Deterministic: same prompt, same tale.
    assert result["text"] == write_tale_result("the fox trades at the bazaar")["text"]
    assert "\n" in result["text"]


def test_with_key_calls_openai_compatible_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BAZAAR_LLM_API_KEY", "test-key")
    monkeypatch.setenv("BAZAAR_LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("BAZAAR_LLM_MODEL", "test-model")

    calls: list[dict] = []

    def fake_post(url: str, **kwargs):
        calls.append({"url": url, **kwargs})
        resp = httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "line one\nline two\nline three"}}]},
        )
        return resp

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    result = llm_mod.write_tale("a tale of two agents")
    assert result == {
        "ok": True,
        "engine": "llm",
        "model": "test-model",
        "text": "line one\nline two\nline three",
    }
    assert calls[0]["url"] == "https://llm.example/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key"
    assert calls[0]["json"]["model"] == "test-model"


def test_configured_llm_failure_is_a_rejectable_deliverable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BAZAAR_LLM_API_KEY", "test-key")

    def boom(url: str, **kwargs):
        raise llm_mod.httpx.ConnectError("no route to llm")

    monkeypatch.setattr(llm_mod.httpx, "post", boom)
    result = llm_mod.write_tale("prompt")
    assert result["ok"] is False
    assert "llm call failed" in result["error"]
    # Crucially: no silent fallback once a key IS configured.
    assert result.get("engine") == "llm"


def test_llm_writer_spec_is_registered_as_per_task() -> None:
    spec = SELLER_BY_KEY["llm-writer"]
    assert spec.pricing_model == "per_task"
    assert spec.price_baz > 0
    # The spec's fn runs through the uniform skill entry.
    assert run_skill(spec, "hello")["ok"] in (True, False)


def write_tale_result(prompt: str):
    return llm_mod.write_tale(prompt)
