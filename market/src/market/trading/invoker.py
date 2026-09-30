"""Seller-agent invocation ports.

`AgentInvoker` covers the instant-call path; task connectors additionally
implement `start_task`/`poll_task`/`cancel_task` (see
`a2a_connector.A2AConnector` for the real A2A implementation). `cancel_task`
is BEST-EFFORT by contract: any transport failure is reported through the
snapshot's `error` field as a CANCELED outcome — the market cancels its own
money state regardless. `SellerTaskSnapshot` is the market-side view of a
seller's A2A task.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx


@dataclass(frozen=True)
class InvocationResult:
    ok: bool
    output: Any = None
    error: str | None = None
    # What the seller's A2A stream actually yielded, in order (v0.2 streaming):
    # e.g. ("task:working", "artifact", "status:completed") or ("message",).
    events: tuple[str, ...] = ()


@dataclass(frozen=True)
class SellerTaskSnapshot:
    """What the market needs to know about a seller-side A2A task."""

    state: str  # SUBMITTED | WORKING | COMPLETED | FAILED | CANCELED | REJECTED
    a2a_task_id: str | None = None
    result: Any = None
    error: str | None = None
    events: tuple[str, ...] = ()
    # True when the market's request timed out mid-flight: the seller-side
    # task is (probably) still running — with a push webhook configured the
    # trade parks in 'working' and waits for the terminal push.
    timed_out: bool = False


class AgentInvoker(Protocol):
    def invoke_call(self, endpoint_url: str, payload: Any) -> InvocationResult: ...


class TaskConnector(Protocol):
    def start_task(
        self,
        endpoint_url: str,
        payload: Any,
        push: Any | None = None,
    ) -> SellerTaskSnapshot: ...

    def poll_task(self, endpoint_url: str, a2a_task_id: str) -> SellerTaskSnapshot: ...

    def cancel_task(self, endpoint_url: str, a2a_task_id: str) -> SellerTaskSnapshot: ...

    def resume_task(
        self, endpoint_url: str, a2a_task_id: str, payload: Any
    ) -> SellerTaskSnapshot: ...


class HttpxInvoker:
    """Legacy Phase 2 stand-in transport; kept for reference and local tests.

    The market uses `A2AConnector` (real A2A protocol) by default now.
    """

    def __init__(self, timeout_seconds: float) -> None:
        self._timeout = timeout_seconds

    def invoke_call(self, endpoint_url: str, payload: Any) -> InvocationResult:
        try:
            resp = httpx.post(endpoint_url, json={"input": payload}, timeout=self._timeout)
        except httpx.HTTPError as exc:
            return InvocationResult(ok=False, error=f"transport error: {exc}")
        if resp.status_code >= 400:
            return InvocationResult(
                ok=False, error=f"seller returned HTTP {resp.status_code}"
            )
        try:
            body = resp.json()
        except ValueError:
            return InvocationResult(ok=False, error="seller response was not JSON")
        if not body.get("ok"):
            reason = str(body.get("error", "seller reported failure"))
            return InvocationResult(ok=False, error=reason)
        return InvocationResult(ok=True, output=body.get("output"))


@dataclass
class FakeInvoker:
    """Test double with settable verdicts for calls and scripted task states."""

    result: InvocationResult | None = None
    task_start: SellerTaskSnapshot = field(
        default_factory=lambda: SellerTaskSnapshot(
            state="SUBMITTED", a2a_task_id="fake-task-1"
        )
    )
    task_polls: list[SellerTaskSnapshot] = field(
        default_factory=lambda: [
            SellerTaskSnapshot(
                state="COMPLETED", a2a_task_id="fake-task-1", result={"done": True}
            )
        ]
    )
    # Best-effort remote-cancel outcome for every cancel_task call; assertions
    # read `cancel_calls` ((endpoint, task_id) tuples in call order).
    task_cancel: SellerTaskSnapshot = field(
        default_factory=lambda: SellerTaskSnapshot(state="CANCELED")
    )
    cancel_calls: list[tuple[str, str]] = field(default_factory=list)
    # Outcome of answering an INPUT_REQUIRED task; `resume_calls` records
    # (endpoint, task_id) in call order.
    task_resume: SellerTaskSnapshot = field(
        default_factory=lambda: SellerTaskSnapshot(state="WORKING")
    )
    resume_calls: list[tuple[str, str]] = field(default_factory=list)

    def invoke_call(self, endpoint_url: str, payload: Any) -> InvocationResult:
        if self.result is not None:
            return self.result
        return InvocationResult(ok=True, output={"echo": payload})

    def start_task(
        self, endpoint_url: str, payload: Any, push: Any | None = None
    ) -> SellerTaskSnapshot:
        return self.task_start

    def poll_task(self, endpoint_url: str, a2a_task_id: str) -> SellerTaskSnapshot:
        if self.task_polls:
            return self.task_polls.pop(0)
        return SellerTaskSnapshot(state="COMPLETED", a2a_task_id=a2a_task_id)

    def cancel_task(self, endpoint_url: str, a2a_task_id: str) -> SellerTaskSnapshot:
        self.cancel_calls.append((endpoint_url, a2a_task_id))
        return self.task_cancel

    def resume_task(
        self, endpoint_url: str, a2a_task_id: str, payload: Any
    ) -> SellerTaskSnapshot:
        self.resume_calls.append((endpoint_url, a2a_task_id))
        return self.task_resume
