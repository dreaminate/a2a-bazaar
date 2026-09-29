"""Buyer-side orchestration planning: pure logic, no I/O.

A *plan* is what a buyer hands their orchestrating agent: a budget the run
must live inside, plus ordered steps. Each step says WHICH capability it needs
(`listing_id`, `skill`, or free-text `query` — cheapest active match wins) and
WHAT to feed it: a literal value, or a reference to an earlier step's output
written `$N` / `$N.path.to.field` (references may sit anywhere inside nested
dicts/lists). Parsing, listing resolution and reference rendering are pure so
they are trivially testable; the HTTP loop lives in `orchestrator`.

Example plan:

    {
      "buyer_ref": "orchestrator",
      "budget": {"per_trade_limit": 5, "total_limit": 10, "auto_accept": true},
      "steps": [
        {"use": {"skill": "summarize"}, "input": "a long text ..."},
        {"use": {"query": "word"},  "input": "$0.summary"}
      ]
    }
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_REF = re.compile(r"^\$(\d+)(?:\.([\w.\-]+))?$")


class PlanError(Exception):
    """A plan is malformed or a reference cannot be resolved."""


@dataclass(frozen=True)
class StepUse:
    listing_id: str | None = None
    skill: str | None = None
    query: str | None = None

    def describe(self) -> str:
        if self.listing_id:
            return f"listing {self.listing_id}"
        if self.skill:
            return f"skill '{self.skill}'"
        return f"query '{self.query}'"


@dataclass(frozen=True)
class Step:
    use: StepUse
    input: Any = None


@dataclass(frozen=True)
class Plan:
    buyer_ref: str
    per_trade_limit: int
    total_limit: int
    auto_accept: bool = True
    steps: tuple[Step, ...] = field(default_factory=tuple)


DEMO_TEXT = (
    "The bazaar lists capabilities from many sellers. A buyer with one goal "
    "may need several of them: one agent compresses the raw text, another "
    "measures the result. The orchestrator chains their outputs, keeps every "
    "trade inside a pre-authorized budget, and stops at the first failure."
)

DEMO_PLAN: dict[str, Any] = {
    "buyer_ref": "orchestrator",
    "budget": {"per_trade_limit": 5, "total_limit": 10, "auto_accept": True},
    "steps": [
        {"use": {"skill": "summarize"}, "input": DEMO_TEXT},
        {"use": {"query": "word"}, "input": "$0.summary"},
        {
            "use": {"query": "json"},
            "input": {"pipeline_note": "compressed then measured", "words_in_summary": "$1.words"},
        },
    ],
}


def parse_plan(doc: Any) -> Plan:
    """Validate a plan document (parsed JSON) into a Plan."""
    if not isinstance(doc, dict):
        raise PlanError("plan must be a JSON object")
    buyer_ref = doc.get("buyer_ref")
    if not isinstance(buyer_ref, str) or not buyer_ref.strip():
        raise PlanError("plan needs a non-empty 'buyer_ref'")

    budget = doc.get("budget", {})
    if not isinstance(budget, dict):
        raise PlanError("'budget' must be an object")
    per_trade = budget.get("per_trade_limit")
    total = budget.get("total_limit")
    if not isinstance(per_trade, int) or isinstance(per_trade, bool) or per_trade <= 0:
        raise PlanError("'budget.per_trade_limit' must be a positive integer")
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        raise PlanError("'budget.total_limit' must be a positive integer")
    if total < per_trade:
        raise PlanError("'budget.total_limit' must be >= per_trade_limit")
    auto_accept = budget.get("auto_accept", True)
    if not isinstance(auto_accept, bool):
        raise PlanError("'budget.auto_accept' must be a boolean")

    raw_steps = doc.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise PlanError("plan needs a non-empty 'steps' array")

    steps: list[Step] = []
    for i, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            raise PlanError(f"step {i} must be an object")
        use = raw.get("use")
        if not isinstance(use, dict):
            raise PlanError(f"step {i} needs a 'use' object")
        use_fields = {
            key: value
            for key, value in (
                ("listing_id", use.get("listing_id")),
                ("skill", use.get("skill")),
                ("query", use.get("query")),
            )
            if value
        }
        if not use_fields:
            raise PlanError(
                f"step {i}: 'use' needs one of listing_id / skill / query"
            )
        for key, value in use_fields.items():
            if not isinstance(value, str):
                raise PlanError(f"step {i}: 'use.{key}' must be a string")
        if "input" not in raw:
            raise PlanError(f"step {i} needs an 'input' (literal or $N reference)")
        steps.append(Step(use=StepUse(**use_fields), input=raw["input"]))

    return Plan(
        buyer_ref=buyer_ref,
        per_trade_limit=per_trade,
        total_limit=total,
        auto_accept=auto_accept,
        steps=tuple(steps),
    )


def resolve_listing(step: Step, listings: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the seller for a step from the market's active listings.

    Precedence: exact listing_id, then skill id, then cheapest listing matching
    the query against agent name / description / skill names. `listings` is
    expected sorted by price ascending (the market's `sort=price_asc`).
    """
    online = [item for item in listings if item.get("status") == "active"]

    if step.use.listing_id:
        return next(
            (item for item in online if item["id"] == step.use.listing_id), None
        )

    if step.use.skill:
        return next(
            (
                item
                for item in online
                if any(s.get("id") == step.use.skill for s in item.get("skills", []))
            ),
            None,
        )

    if step.use.query:
        needle = step.use.query.lower()

        def matches(item: dict[str, Any]) -> bool:
            hay = " ".join(
                [item.get("agent_name", ""), item.get("description", "")]
                + [s.get("id", "") + " " + s.get("name", "") for s in item.get("skills", [])]
            ).lower()
            return needle in hay

        return next((item for item in online if matches(item)), None)

    return None


def _lookup(container: Any, path: str) -> Any:
    """Navigate a dotted path over dicts (keys) and lists (indices)."""
    node = container
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise PlanError(f"reference path '{path}' not found in step output")
    return node


def render_input(value: Any, results: list[Any]) -> Any:
    """Replace `$N` / `$N.path` references with earlier step outputs.

    A reference must be the WHOLE string (`"$0.summary"`), but may appear as a
    value anywhere inside nested dicts and lists.
    """
    if isinstance(value, str):
        match = _REF.match(value)
        if not match:
            return value
        index_s, path = match.groups()
        index = int(index_s)
        if index >= len(results):
            raise PlanError(f"reference ${index} has no step output yet")
        return _lookup(results[index], path) if path else results[index]
    if isinstance(value, dict):
        return {key: render_input(item, results) for key, item in value.items()}
    if isinstance(value, list):
        return [render_input(item, results) for item in value]
    return value


__all__ = [
    "DEMO_PLAN",
    "Plan",
    "PlanError",
    "Step",
    "StepUse",
    "parse_plan",
    "render_input",
    "resolve_listing",
]
