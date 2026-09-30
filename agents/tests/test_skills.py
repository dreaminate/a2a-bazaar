"""Deterministic skill functions: the sold capabilities themselves."""

from __future__ import annotations

import json

from bazaar_agents.skills import SELLER_BY_KEY, SELLERS, run_skill


def test_sellers_cover_both_pricing_models() -> None:
    models = {s.pricing_model for s in SELLERS}
    assert models == {"per_call", "per_task"}
    # Five key-free scripted sellers, the two smoke-only fixtures (hung and
    # ask-input summarizers), plus the optional llm-writer (key-free until
    # BAZAAR_LLM_API_KEY is set).
    assert len(SELLERS) == 8
    assert all(s.price_baz > 0 for s in SELLERS)


def test_word_counter() -> None:
    out = run_skill(SELLER_BY_KEY["word-counter"], "hello bazaar world")
    assert out["words"] == 3
    assert out["characters"] == len("hello bazaar world")


def test_json_formatter_round_trip() -> None:
    out = run_skill(SELLER_BY_KEY["json-formatter"], '{"b":1,"a":2}')
    assert out["ok"] is True
    assert json.loads(out["formatted"]) == {"a": 2, "b": 1}
    bad = run_skill(SELLER_BY_KEY["json-formatter"], "{not json")
    assert bad["ok"] is False


def test_regex_tester() -> None:
    payload = json.dumps({"pattern": r"\d+", "subject": "a1 bb22 ccc333"})
    out = run_skill(SELLER_BY_KEY["regex-tester"], payload)
    assert out["ok"] is True
    assert out["matches"] == ["1", "22", "333"]


def test_csv_analyzer_numeric_columns() -> None:
    csv = "name,score\nalice,10\nbob,20\ncarol,30"
    out = run_skill(SELLER_BY_KEY["csv-analyzer"], csv)
    assert out["ok"] is True
    assert out["rows"] == 3
    assert out["columns"]["score"]["min"] == 10
    assert out["columns"]["score"]["max"] == 30


def test_summarizer_is_extractive_and_deterministic() -> None:
    text = (
        "Agents list capabilities on the market. "
        "Irrelevant filler sentence about nothing. "
        "Buyers compare prices and buy capabilities from agents."
    )
    first = run_skill(SELLER_BY_KEY["text-summarizer"], text)
    second = run_skill(SELLER_BY_KEY["text-summarizer"], text)
    assert first == second  # deterministic: no LLM anywhere
    assert first["ok"] is True
    assert first["sentences_kept"] <= 2
    assert "filler" not in first["summary"]


def test_text_wrapper_inputs() -> None:
    # {"text": ...} JSON wrappers are unwrapped; raw dicts are passed as text.
    out = run_skill(SELLER_BY_KEY["word-counter"], {"text": "one two three"})
    assert out["words"] == 3
