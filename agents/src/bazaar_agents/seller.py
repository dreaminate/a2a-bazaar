"""One scripted A2A seller agent: an AgentCard plus a deterministic skill.

Usage (one process per seller):
    uv run python -m bazaar_agents.seller --spec word-counter \
        --port 9001 --public-url http://seller-word-counter:9001/

per_call sellers answer with a single Message (A2A immediate-response
workflow). per_task sellers run the asynchronous workflow: they publish a
Task in WORKING, then the artifact and a terminal COMPLETED status update —
fast enough for demos, but semantically a real task lifecycle.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from typing import Any

import httpx
import uvicorn
from a2a.server.agent_execution.agent_executor import AgentExecutor
from a2a.server.agent_execution.context import RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.fastapi_routes import add_a2a_routes_to_fastapi
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.routes.rest_routes import create_rest_routes
from a2a.server.tasks.base_push_notification_sender import BasePushNotificationSender
from a2a.server.tasks.inmemory_push_notification_config_store import (
    InMemoryPushNotificationConfigStore,
)
from a2a.server.tasks.inmemory_task_store import InMemoryTaskStore
from a2a.types import (
    AgentCard,
    Artifact,
    Message,
    Part,
    Role,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from fastapi import FastAPI

from bazaar_agents.skills import SELLER_BY_KEY, SellerSpec, run_skill


def build_agent_card(spec: SellerSpec, public_url: str) -> AgentCard:
    return AgentCard(
        name=spec.name,
        description=spec.description,
        version="1.0.0",
        supported_interfaces=[{"url": public_url, "protocol_binding": "JSONRPC"}],
        # v0.2: sellers serve message/stream (SSE); the market's connector
        # opts into it and consumes the full event stream.
        capabilities={"streaming": True},
        skills=[
            {
                "id": spec.skill_id,
                "name": spec.skill_name,
                "description": spec.skill_description,
                "tags": list(spec.tags),
            }
        ],
    )


def _json_part(payload: Any) -> Part:
    return Part(text=json.dumps(payload, ensure_ascii=False))


def _input_payload(context: RequestContext) -> Any:
    message = context.message
    if message is None:
        return ""
    texts = [p.text for p in message.parts if p.text]
    raw = "\n".join(texts)
    try:
        return json.loads(raw)
    except ValueError:
        return raw


class SkillExecutor(AgentExecutor):
    """Runs one deterministic skill and answers over the A2A event queue."""

    def __init__(
        self, spec: SellerSpec, task_delay_ms: int = 0, *, ask_input: bool = False
    ) -> None:
        self._spec = spec
        # A visible WORKING window: with a delay, the market's streaming
        # request sees WORKING first and the terminal state arrives via A2A
        # push notification — the exact flow push exists for.
        self._task_delay = max(0, task_delay_ms) / 1000.0
        # INPUT_REQUIRED fixture mode: the first execute parks the task in
        # INPUT_REQUIRED (the stream ends when execute returns); the client answers with a
        # new message bound to the task id, which invokes execute AGAIN — the
        # loaded task's state is how we recognize the resume — and the skill
        # runs on the answer text, delivering artifact + COMPLETED.
        self._ask_input = ask_input

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        message = context.message
        context_id = (message.context_id if message else "") or (context.context_id or "")
        if self._spec.pricing_model == "per_call":
            result = run_skill(self._spec, _input_payload(context))
            reply = Message(
                role=Role.ROLE_AGENT,
                parts=[_json_part(result)],
                message_id=uuid.uuid4().hex,
                context_id=context_id,
            )
            await event_queue.enqueue_event(reply)
            return

        task_id = context.task_id or uuid.uuid4().hex
        current = context.current_task
        if (
            self._ask_input
            and current is not None
            and current.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
        ):
            # The buyer's answer arrived: deliver on the resumed task.
            result = run_skill(self._spec, _input_payload(context))
            await event_queue.enqueue_event(
                TaskArtifactUpdateEvent(
                    task_id=task_id,
                    context_id=context_id,
                    artifact=Artifact(
                        artifact_id="result",
                        name="skill result",
                        parts=[_json_part(result)],
                    ),
                    last_chunk=True,
                )
            )
            await event_queue.enqueue_event(
                TaskStatusUpdateEvent(
                    task_id=task_id,
                    context_id=context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
                )
            )
            return

        await event_queue.enqueue_event(
            Task(
                id=task_id,
                context_id=context_id,
                status=TaskStatus(state=TaskState.TASK_STATE_WORKING),
            )
        )
        if self._task_delay:
            await asyncio.sleep(self._task_delay)
        if self._ask_input:
            await event_queue.enqueue_event(
                TaskStatusUpdateEvent(
                    task_id=task_id,
                    context_id=context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_INPUT_REQUIRED),
                )
            )
            return
        result = run_skill(self._spec, _input_payload(context))
        await event_queue.enqueue_event(
            TaskArtifactUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                artifact=Artifact(
                    artifact_id="result",
                    name="skill result",
                    parts=[_json_part(result)],
                ),
                last_chunk=True,
            )
        )
        await event_queue.enqueue_event(
            TaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
            )
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        return None


def build_seller_app(
    spec: SellerSpec,
    public_url: str,
    *,
    task_delay_ms: int = 0,
    ask_input: bool = False,
) -> FastAPI:
    card = build_agent_card(spec, public_url)
    # A2A push notifications: buyers (the market) may register a webhook per
    # task; the SDK then POSTs every task event to it, authenticated by the
    # per-task token from the push config.
    push_config_store = InMemoryPushNotificationConfigStore()
    push_sender = BasePushNotificationSender(httpx.AsyncClient(), push_config_store)
    handler = DefaultRequestHandlerV2(
        agent_executor=SkillExecutor(
            spec, task_delay_ms, ask_input=ask_input
        ),
        task_store=InMemoryTaskStore(),
        agent_card=card,
        push_config_store=push_config_store,
        push_sender=push_sender,
    )
    app = FastAPI(title=f"a2a-bazaar seller: {spec.name}", version="1.0.0")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "seller": spec.name}

    add_a2a_routes_to_fastapi(
        app,
        agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(handler, rpc_url="/"),
        rest_routes=create_rest_routes(handler),
    )
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one a2a-bazaar seller agent")
    parser.add_argument("--spec", required=True, choices=sorted(SELLER_BY_KEY))
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument(
        "--public-url",
        required=True,
        help="Base URL other services use to reach this agent (card interface URL)",
    )
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument(
        "--task-delay-ms",
        type=int,
        default=0,
        help="per_task sellers wait this long in WORKING before delivering "
        "(makes the push-notification flow observable)",
    )
    parser.add_argument(
        "--ask-input",
        action="store_true",
        help="per_task fixture mode: park the task in A2A INPUT_REQUIRED and "
        "deliver on the buyer's answer (exercises the market's /input path)",
    )
    args = parser.parse_args()

    spec = SELLER_BY_KEY[args.spec]
    app = build_seller_app(
        spec, args.public_url, task_delay_ms=args.task_delay_ms, ask_input=args.ask_input
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


__all__ = [
    "build_agent_card",
    "build_seller_app",
    "main",
]


if __name__ == "__main__":
    main()
