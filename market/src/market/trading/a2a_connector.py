"""A2A connector: bridges the synchronous trading service to the a2a-sdk client.

This replaces the Phase 2 JSON-over-HTTP stand-in: the market now speaks the
real A2A protocol (JSON-RPC message/send + tasks/get) to seller agents.

Each operation runs its own short-lived event loop and HTTP client — the
trading service is synchronous (SQLAlchemy/SQLite), and demo-scale traffic
makes per-call setup the simplest correct option.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.client.errors import A2AClientTimeoutError
from a2a.types import (
    CancelTaskRequest,
    GetTaskRequest,
    Message,
    Part,
    Role,
    SendMessageConfiguration,
    SendMessageRequest,
)

from market.trading.invoker import InvocationResult, SellerTaskSnapshot

# A2A TaskState enum names minus the TASK_STATE_ prefix.
_TERMINAL_STATES = {"COMPLETED", "FAILED", "CANCELED", "REJECTED"}


def _state_name(value: int) -> str:
    from a2a.types import TaskState

    name = TaskState.Name(value).removeprefix("TASK_STATE_")
    return "unknown" if name == "UNSPECIFIED" else name


def _parts_text(parts: list[Part]) -> str:
    return "\n".join(p.text for p in parts if p.text)


def _parse_result(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


class A2AConnector:
    """Synchronous facade implementing the market's invocation ports.

    v0.2: `ClientConfig(streaming=True)` makes `send_message` use the A2A
    `message/stream` SSE transport whenever the seller's AgentCard advertises
    streaming (falling back to `message/send` otherwise, per the SDK). The
    whole event stream is consumed — task snapshots, artifact updates and
    status updates — and recorded as an ordered event trace.
    """

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self._timeout = timeout_seconds

    # --- shared async plumbing -------------------------------------------------

    async def _run(self, endpoint_url: str, operation):
        async with httpx.AsyncClient(timeout=self._timeout) as http:
            factory = ClientFactory(
                ClientConfig(streaming=True, polling=False, httpx_client=http)
            )
            client = await factory.create_from_url(endpoint_url)
            try:
                # HARD wall over the whole operation: SSE streams send
                # keep-alive heartbeats that keep resetting httpx's
                # read-timeout indefinitely, so a slow (but alive) seller
                # would otherwise hang the call forever. wait_for makes
                # seller_timeout_seconds mean what it says.
                #
                # The operation is SHIELDED so the wall cannot discard what
                # it already collected: asyncio.wait_for cancels with
                # CancelledError, which `_send`'s timeout handling would
                # otherwise never see — every timeout-parked trade lost its
                # stream events AND the seller task id. On the wall we cancel
                # ourselves; cancellation-aware operations (`_send`) return
                # their partials, the rest surface as TimeoutError.
                shielded = asyncio.ensure_future(operation(client))
                try:
                    return await asyncio.wait_for(
                        asyncio.shield(shielded), timeout=self._timeout
                    )
                except TimeoutError:
                    shielded.cancel()
                    try:
                        return await shielded
                    except asyncio.CancelledError:
                        raise TimeoutError from None
            finally:
                await client.close()

    @staticmethod
    def _request(
        payload: Any, push: Any | None = None, task_id: str | None = None
    ) -> SendMessageRequest:
        text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
        message = Message(
            role=Role.ROLE_USER,
            parts=[Part(text=text)],
            message_id=uuid.uuid4().hex,
            task_id=task_id,
        )
        request = SendMessageRequest(message=message)
        if push is not None:
            # Register the market's A2A push-notification webhook for the task
            # created by this message (per-trade token, verified on arrival).
            request.configuration.CopyFrom(
                SendMessageConfiguration(task_push_notification_config=push)
            )
        return request

    async def _send(
        self,
        client,
        payload: Any,
        push: Any | None = None,
        task_id: str | None = None,
    ) -> tuple[Message | None, Any, list[str], bool]:
        """Send message/send-stream; return (reply, final_task, event_trace,
        timed_out).

        Artifact updates arrive as separate streaming events; they are merged
        back onto the final task so downstream `_artifacts_result` sees them.
        On a read TIMEOUT everything collected so far is kept (typically the
        WORKING task event with its id) and `timed_out=True` is reported, so
        callers can park the trade instead of failing it. With `task_id` the
        message continues an EXISTING seller task (the INPUT_REQUIRED answer
        path) instead of starting a new one.
        """
        final_task = None
        reply = None
        events: list[str] = []
        artifacts = []
        timed_out = False
        try:
            async for resp in client.send_message(
                self._request(payload, push, task_id)
            ):
                if resp.HasField("message"):
                    reply = resp.message
                    events.append("message")
                elif resp.HasField("task"):
                    final_task = resp.task
                    events.append(f"task:{_state_name(resp.task.status.state).lower()}")
                elif resp.HasField("status_update"):
                    final_task = _task_from_status(final_task, resp)
                    state = (
                        _state_name(resp.status_update.status.state)
                        if resp.status_update.HasField("status")
                        else "unknown"
                    )
                    events.append(f"status:{state.lower()}")
                elif resp.HasField("artifact_update"):
                    artifacts.append(resp.artifact_update.artifact)
                    events.append("artifact")
        except (
            httpx.TimeoutException,
            TimeoutError,
            A2AClientTimeoutError,
            asyncio.CancelledError,
        ):
            # CancelledError is the hard wall's own cancellation (see `_run`):
            # keep everything collected so far and report timed_out — the
            # caller parks the trade WITH its seller task id instead of
            # losing it. No external canceller exists here (per-call loop).
            timed_out = True
        if final_task is not None and artifacts:
            final_task.artifacts.extend(artifacts)
        return reply, final_task, events, timed_out

    # --- ports ------------------------------------------------------------------

    def invoke_call(self, endpoint_url: str, payload: Any) -> InvocationResult:
        try:
            reply, task, events, _timed_out = asyncio.run(
                self._run(endpoint_url, lambda client: self._send(client, payload))
            )
        except Exception as exc:  # transport, protocol, card resolution
            return InvocationResult(ok=False, error=f"a2a error: {exc}")

        if reply is not None:
            return InvocationResult(
                ok=True, output=_parse_result(_parts_text(reply.parts)), events=tuple(events)
            )
        if task is not None:
            state = _state_name(task.status.state)
            if state in ("COMPLETED",):
                return InvocationResult(
                    ok=True, output=_artifacts_result(task), events=tuple(events)
                )
            return InvocationResult(
                ok=False,
                error=f"per_call seller returned task in state {state}",
                events=tuple(events),
            )
        return InvocationResult(ok=False, error="seller returned an empty response")

    def start_task(
        self, endpoint_url: str, payload: Any, push: Any | None = None
    ) -> SellerTaskSnapshot:
        try:
            reply, task, events, timed_out = asyncio.run(
                self._run(endpoint_url, lambda client: self._send(client, payload, push))
            )
        except (httpx.TimeoutException, TimeoutError, A2AClientTimeoutError):
            # Timed out before any event arrived (connection or card fetch).
            return SellerTaskSnapshot(
                state="WORKING",
                timed_out=True,
                error="a2a timeout: request ended before any seller event",
            )
        except Exception as exc:
            return SellerTaskSnapshot(state="FAILED", error=f"a2a error: {exc}")
        if task is not None:
            state = _state_name(task.status.state)
            return SellerTaskSnapshot(
                state=state,
                a2a_task_id=task.id or None,
                result=_artifacts_result(task) if state in _TERMINAL_STATES else None,
                events=tuple(events),
                timed_out=timed_out,
            )
        if timed_out:  # no task event arrived before the timeout
            return SellerTaskSnapshot(
                state="WORKING",
                timed_out=True,
                error="a2a timeout: no task event from the seller in time",
            )
        if reply is not None:  # defensive: message-only seller
            return SellerTaskSnapshot(
                state="COMPLETED",
                result=_parse_result(_parts_text(reply.parts)),
                events=tuple(events),
            )
        return SellerTaskSnapshot(state="FAILED", error="seller returned an empty response")

    def poll_task(self, endpoint_url: str, a2a_task_id: str) -> SellerTaskSnapshot:
        async def operation(client):
            return await client.get_task(GetTaskRequest(id=a2a_task_id))

        try:
            task = asyncio.run(self._run(endpoint_url, operation))
        except (httpx.TimeoutException, TimeoutError, A2AClientTimeoutError):
            # The seller is slow, not failed: report what we know and let the
            # caller keep waiting (push may deliver the terminal state).
            return SellerTaskSnapshot(
                state="WORKING",
                a2a_task_id=a2a_task_id,
                timed_out=True,
                error="a2a timeout while polling; task presumed still working",
            )
        except Exception as exc:
            return SellerTaskSnapshot(
                state="FAILED", a2a_task_id=a2a_task_id, error=f"a2a error: {exc}"
            )
        state = _state_name(task.status.state)
        return SellerTaskSnapshot(
            state=state,
            a2a_task_id=a2a_task_id,
            result=_artifacts_result(task) if state in _TERMINAL_STATES else None,
        )

    def cancel_task(self, endpoint_url: str, a2a_task_id: str) -> SellerTaskSnapshot:
        """Best-effort A2A CancelTask: the market refunds regardless of outcome.

        ANY failure (dead seller, unreachable card, timeout, protocol error)
        still reports state=CANCELED with the error recorded — the money state
        is the MARKET's state, the remote cancel is a courtesy to the seller
        (it interrupts producers hung in long sleeps).
        """
        async def operation(client):
            return await client.cancel_task(CancelTaskRequest(id=a2a_task_id))

        try:
            task = asyncio.run(self._run(endpoint_url, operation))
        except Exception as exc:
            return SellerTaskSnapshot(
                state="CANCELED",
                a2a_task_id=a2a_task_id,
                error=f"a2a error: {exc}",
            )
        state = _state_name(task.status.state)
        return SellerTaskSnapshot(
            state=state,
            a2a_task_id=a2a_task_id,
            error=None if state == "CANCELED" else f"seller task ended {state}",
        )

    def resume_task(
        self, endpoint_url: str, a2a_task_id: str, payload: Any
    ) -> SellerTaskSnapshot:
        """Answer an INPUT_REQUIRED task: message/send bound to the task id.

        Same stream/wall semantics as `start_task`; the seller consumes the
        message within its existing task and the returned snapshot mirrors
        like any other live state. A transport failure (state=FAILED with an
        error, no stream events) means the message never landed — the trade
        stays answerable, it must NOT be failed.
        """
        try:
            reply, task, events, timed_out = asyncio.run(
                self._run(
                    endpoint_url,
                    lambda client: self._send(client, payload, task_id=a2a_task_id),
                )
            )
        except (httpx.TimeoutException, TimeoutError, A2AClientTimeoutError):
            return SellerTaskSnapshot(
                state="WORKING",
                a2a_task_id=a2a_task_id,
                timed_out=True,
                error="a2a timeout: answer sent but no seller event in time",
            )
        except Exception as exc:
            return SellerTaskSnapshot(
                state="FAILED", a2a_task_id=a2a_task_id, error=f"a2a error: {exc}"
            )
        if task is not None:
            state = _state_name(task.status.state)
            return SellerTaskSnapshot(
                state=state,
                a2a_task_id=task.id or a2a_task_id,
                result=_artifacts_result(task) if state in _TERMINAL_STATES else None,
                events=tuple(events),
                timed_out=timed_out,
            )
        if timed_out:
            return SellerTaskSnapshot(
                state="WORKING",
                a2a_task_id=a2a_task_id,
                timed_out=True,
                error="a2a timeout: no task event from the seller in time",
            )
        if reply is not None:  # defensive: message-only answer
            return SellerTaskSnapshot(
                state="WORKING",
                a2a_task_id=a2a_task_id,
                events=tuple(events),
            )
        return SellerTaskSnapshot(
            state="FAILED", a2a_task_id=a2a_task_id, error="seller returned an empty response"
        )


def _artifacts_result(task) -> Any:
    """Collect artifact parts into a result payload (single JSON when possible)."""
    texts = [p.text for artifact in task.artifacts for p in artifact.parts if p.text]
    if not texts:
        return None
    if len(texts) == 1:
        return _parse_result(texts[0])
    return [_parse_result(t) for t in texts]


def _task_from_status(current, update):
    """Track task state from a status-update event in the A2A stream."""
    event = update.status_update
    state = event.status.state if event.HasField("status") else 0
    if current is None:
        from a2a.types import Task, TaskStatus

        return Task(id=event.task_id, context_id=event.context_id,
                    status=TaskStatus(state=state))
    current.status.state = state
    return current
