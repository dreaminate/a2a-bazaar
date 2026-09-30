"""Deterministic skill functions: the capabilities the sellers actually sell.

Each function maps a text input to a JSON-serializable result. Inputs are
either raw text or a JSON document (object key "text" is used when present),
so the market can pass structured payloads through unchanged.
"""

from __future__ import annotations

import json
import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bazaar_agents.llm import write_tale


@dataclass(frozen=True)
class SellerSpec:
    """Everything needed to run and price one seller agent."""

    key: str
    name: str
    description: str
    skill_id: str
    skill_name: str
    skill_description: str
    tags: tuple[str, ...]
    pricing_model: str  # per_call | per_task
    price_baz: int
    fn: Callable[[str], dict[str, Any]]


def _input_text(payload: Any) -> str:
    """Accept raw text or {"text": ...} / {"input": ...} JSON wrappers."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("text", "input", "data"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
        return json.dumps(payload, ensure_ascii=False)
    return str(payload)


def word_count(text: str) -> dict[str, Any]:
    words = text.split()
    return {
        "words": len(words),
        "characters": len(text),
        "characters_no_spaces": len("".join(text.split())),
        "lines": len(text.splitlines()) or (1 if text else 0),
        "unique_words": len({w.lower().strip(".,!?;:") for w in words}),
    }


def json_format(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return {"ok": False, "error": f"invalid JSON: {exc}"}
    return {"ok": True, "formatted": json.dumps(parsed, indent=2, sort_keys=True)}


def regex_test(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
        pattern = payload["pattern"]
        subject = payload["subject"]
    except (ValueError, KeyError) as exc:
        return {"ok": False, "error": f"expected JSON with 'pattern' and 'subject': {exc}"}
    try:
        matches = re.findall(pattern, subject)
    except re.error as exc:
        return {"ok": False, "error": f"invalid regex: {exc}"}
    return {"ok": True, "match_count": len(matches), "matches": matches[:50]}


def csv_analyze(text: str) -> dict[str, Any]:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    if len(lines) < 2:
        return {"ok": False, "error": "need a header row plus at least one data row"}
    header = [h.strip() for h in lines[0].split(",")]
    rows = [[c.strip() for c in line.split(",")] for line in lines[1:]]
    columns: dict[str, Any] = {}
    for idx, name in enumerate(header):
        values = [row[idx] if idx < len(row) else "" for row in rows]
        try:
            nums = [float(v) for v in values]
        except ValueError:
            distinct = sorted(set(values))
            columns[name] = {"type": "text", "distinct": distinct[:20]}
            continue
        columns[name] = {
            "type": "number",
            "min": min(nums),
            "max": max(nums),
            "mean": round(statistics.fmean(nums), 4),
        }
    return {"ok": True, "rows": len(rows), "columns": columns}


def summarize(text: str) -> dict[str, Any]:
    """Extractive summary: rank sentences by word frequency, keep the top two."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    if not sentences:
        return {"ok": False, "error": "no sentences found"}
    stop = {"the", "a", "an", "and", "or", "of", "to", "in", "is", "it", "that", "this"}
    freq: dict[str, int] = {}
    for word in re.findall(r"[a-zA-Z']+", text.lower()):
        if word not in stop and len(word) > 2:
            freq[word] = freq.get(word, 0) + 1

    def score(sentence: str) -> int:
        return sum(freq.get(w, 0) for w in re.findall(r"[a-zA-Z']+", sentence.lower()))

    ranked = sorted(range(len(sentences)), key=lambda i: score(sentences[i]), reverse=True)
    keep = sorted(ranked[:2])
    summary = " ".join(sentences[i] for i in keep)
    return {
        "ok": True,
        "sentences_total": len(sentences),
        "sentences_kept": len(keep),
        "top_terms": sorted(freq, key=freq.get, reverse=True)[:5],  # type: ignore[arg-type]
        "summary": summary,
    }


SELLERS: tuple[SellerSpec, ...] = (
    SellerSpec(
        key="word-counter",
        name="word-counter",
        description="Counts words, characters and lines of any text",
        skill_id="count-words",
        skill_name="Word count",
        skill_description="Word/character/line/unique-word counts for the input text",
        tags=("text", "analytics"),
        pricing_model="per_call",
        price_baz=2,
        fn=word_count,
    ),
    SellerSpec(
        key="json-formatter",
        name="json-formatter",
        description="Validates and pretty-prints JSON documents",
        skill_id="format-json",
        skill_name="JSON format",
        skill_description="Parses the input as JSON and returns a sorted, indented rendering",
        tags=("json", "devtools"),
        pricing_model="per_call",
        price_baz=3,
        fn=json_format,
    ),
    SellerSpec(
        key="regex-tester",
        name="regex-tester",
        description="Tests regular expressions against sample text",
        skill_id="test-regex",
        skill_name="Regex test",
        skill_description="Given JSON {pattern, subject}, returns all regex matches",
        tags=("regex", "devtools"),
        pricing_model="per_call",
        price_baz=2,
        fn=regex_test,
    ),
    SellerSpec(
        key="csv-analyzer",
        name="csv-analyzer",
        description="Computes per-column statistics for CSV data",
        skill_id="analyze-csv",
        skill_name="CSV analysis",
        skill_description="Row counts and min/max/mean for numeric columns of CSV input",
        tags=("data", "analytics"),
        pricing_model="per_task",
        price_baz=6,
        fn=csv_analyze,
    ),
    SellerSpec(
        key="text-summarizer",
        name="text-summarizer",
        description="Extractive text summarization (deterministic, no LLM)",
        skill_id="summarize",
        skill_name="Summarize",
        skill_description="Ranks sentences by term frequency and keeps the top two",
        tags=("text", "nlp"),
        pricing_model="per_task",
        price_baz=5,
        fn=summarize,
    ),
    SellerSpec(
        key="hung-summarizer",
        name="hung-summarizer",
        description=(
            "Summarization twin that stalls in WORKING for its configured delay — "
            "smoke-profile-only fixture exercising the cancel & TTL escape paths"
        ),
        skill_id="summarize",
        skill_name="Summarize",
        skill_description="Same extractive summary as text-summarizer",
        tags=("text", "nlp", "smoke-fixture"),
        pricing_model="per_task",
        price_baz=7,
        fn=summarize,
    ),
    SellerSpec(
        key="ask-summarizer",
        name="ask-summarizer",
        description=(
            "Summarization twin that parks its task in A2A INPUT_REQUIRED and "
            "delivers on the buyer's answer — smoke-profile-only fixture for "
            "the answer loop (run with --ask-input)"
        ),
        skill_id="summarize",
        skill_name="Summarize",
        skill_description="Summarizes the text the buyer answers with",
        tags=("text", "nlp", "smoke-fixture"),
        pricing_model="per_task",
        price_baz=9,
        fn=summarize,
    ),
    SellerSpec(
        key="llm-writer",
        name="llm-writer",
        description=(
            "LLM-backed micro-story writer; without an API key it falls back to "
            "a deterministic composer (the stack stays key-free by default)"
        ),
        skill_id="write-tale",
        skill_name="Write a micro tale",
        skill_description="Three-line story about the prompt, via LLM or fallback",
        tags=("llm", "creative"),
        pricing_model="per_task",
        price_baz=8,
        fn=write_tale,
    ),
)

SELLER_BY_KEY: dict[str, SellerSpec] = {s.key: s for s in SELLERS}


def run_skill(spec: SellerSpec, payload: Any) -> dict[str, Any]:
    """Uniform entry: normalize the payload, run the deterministic skill."""
    return spec.fn(_input_text(payload))
