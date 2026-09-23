"""Seller-agent invocation port for the instant-call path.

Phase 2 ships the port plus a plain JSON-over-HTTP implementation so the
trading loop is testable end to end; Phase 3 replaces the HTTP transport
with the a2a-sdk client speaking the A2A protocol to the scripted agents.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx


@dataclass(frozen=True)
class InvocationResult:
    ok: bool
    output: Any = None
    error: str | None = None


class AgentInvoker(Protocol):
    def invoke_call(self, endpoint_url: str, payload: Any) -> InvocationResult: ...


class HttpxInvoker:
    """POST the payload to the seller endpoint; expect {ok, output} JSON.

    The transport shape is a v0.1 stand-in for the A2A protocol call that
    Phase 3 wires in; the trading loop only depends on the port above.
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
    """Test double with a settable verdict, mirroring FakeProber."""

    result: InvocationResult | None = None

    def invoke_call(self, endpoint_url: str, payload: Any) -> InvocationResult:
        if self.result is not None:
            return self.result
        return InvocationResult(ok=True, output={"echo": payload})
