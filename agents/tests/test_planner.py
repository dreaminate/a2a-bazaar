"""Buyer-side orchestration planning: parsing, resolution, output chaining."""

from __future__ import annotations

import pytest

from bazaar_agents.planner import (
    DEMO_PLAN,
    PlanError,
    parse_plan,
    render_input,
    resolve_listing,
)

LISTINGS = [
    {
        "id": "sum-id",
        "agent_name": "text-summarizer",
        "description": "Extractive text summarization",
        "status": "active",
        "skills": [{"id": "summarize", "name": "Summarize"}],
    },
    {
        "id": "wc-id",
        "agent_name": "word-counter",
        "description": "Counts words",
        "status": "active",
        "skills": [{"id": "count-words", "name": "Word count"}],
    },
    {
        "id": "delisted-id",
        "agent_name": "ghost",
        "description": "offline now",
        "status": "delisted",
        "skills": [{"id": "summarize", "name": "Summarize"}],
    },
]


def test_parse_demo_plan_round_trips() -> None:
    plan = parse_plan(DEMO_PLAN)
    assert plan.buyer_ref == "orchestrator"
    assert plan.per_trade_limit == 5 and plan.total_limit == 10
    assert plan.auto_accept is True
    assert len(plan.steps) == 3


@pytest.mark.parametrize(
    "doc",
    [
        [],
        {"buyer_ref": ""},
        {"buyer_ref": "b", "budget": {"per_trade_limit": 0, "total_limit": 5}},
        {"buyer_ref": "b", "budget": {"per_trade_limit": 5, "total_limit": 4}},
        {"buyer_ref": "b", "steps": []},
        {"buyer_ref": "b", "steps": [{"input": "x"}]},
        {"buyer_ref": "b", "steps": [{"use": {"skill": 3}, "input": "x"}]},
        {"buyer_ref": "b", "steps": [{"use": {"skill": "s"}}]},
    ],
)
def test_malformed_plans_are_rejected(doc) -> None:
    with pytest.raises(PlanError):
        parse_plan(doc)


def one_step_plan(use: dict) -> object:
    return {"buyer_ref": "b", "budget": {"per_trade_limit": 5, "total_limit": 10},
            "steps": [{"use": use, "input": 0}]}


def test_resolve_by_listing_id_beats_other_criteria() -> None:
    plan = parse_plan(one_step_plan({"listing_id": "wc-id", "skill": "summarize"}))
    assert resolve_listing(plan.steps[0], LISTINGS)["id"] == "wc-id"


def test_resolve_by_skill_skips_delisted() -> None:
    # 'summarize' exists on a delisted listing and an active one: active wins.
    step = parse_plan(one_step_plan({"skill": "summarize"})).steps[0]
    assert resolve_listing(step, LISTINGS)["id"] == "sum-id"


def test_resolve_by_query_matches_name_description_or_skill() -> None:
    cases = [("word-counter", "wc-id"), ("counts", "wc-id"), ("Summarize", "sum-id")]
    for needle, expected in cases:
        step = parse_plan(one_step_plan({"query": needle})).steps[0]
        assert resolve_listing(step, LISTINGS)["id"] == expected, needle


def test_resolve_returns_none_when_nothing_matches() -> None:
    step = parse_plan(one_step_plan({"query": "translation"})).steps[0]
    assert resolve_listing(step, LISTINGS) is None


def test_render_input_chains_whole_and_path_references() -> None:
    results = [
        {"summary": "short text", "top_terms": ["bazaar", "agents"]},
        {"words": 2},
    ]
    assert render_input("$0", results) == results[0]
    assert render_input("$0.summary", results) == "short text"
    assert render_input("$0.top_terms.1", results) == "agents"
    assert render_input("plain $ not a ref", results) == "plain $ not a ref"


def test_render_input_walks_nested_structures() -> None:
    template = {"note": "chain", "meta": {"words": "$1.words", "terms": ["$0.top_terms.0"]}}
    rendered = render_input(template, [{"top_terms": ["bazaar"]}, {"words": 1}])
    assert rendered == {"note": "chain", "meta": {"words": 1, "terms": ["bazaar"]}}


def test_render_input_rejects_forward_and_missing_references() -> None:
    with pytest.raises(PlanError):
        render_input("$1", [ {"ok": True} ])
    with pytest.raises(PlanError):
        render_input("$0.nope", [ {"ok": True} ])
