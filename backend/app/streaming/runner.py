"""Runs the agent in a background task, decoupled from any HTTP request, publishing to the broker."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from ag_ui.core import (
    EventType,
    RunAgentInput,
    RunErrorEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    UserMessage,
)
from pydantic_ai import CancellationToken
from pydantic_ai.agent import AgentRunResult
from pydantic_ai.exceptions import RunCancelled
from pydantic_ai.messages import ModelMessage
from pydantic_ai.ui.ag_ui import AGUIAdapter

from ..agent import agent
from ..store import repo
from .broker import ThreadChannel, broker

log = logging.getLogger(__name__)

RUN_FAILED_MESSAGE = "The assistant couldn't finish its answer. Please try again."
"""What tabs are told when a run fails. The actual error is only logged: it can hold internal details."""


class RunInProgress(Exception):
    pass


async def start_run(thread_id: str, text: str, message_id: str | None = None) -> str:
    ch = await broker.channel(thread_id)  # may raise ThreadNotFound
    # No `await` between the check and the assignment: two tabs racing can't both start a run.
    if ch.active_run_id is not None:
        raise RunInProgress(ch.active_run_id)
    run_id = str(uuid.uuid4())
    ch.active_run_id = run_id
    ch.buffer.clear()
    ch.cancel_token = CancellationToken()
    ch.task = asyncio.create_task(_execute(ch, run_id, text, message_id or str(uuid.uuid4())))
    return run_id


def cancel_run(thread_id: str, run_id: str) -> bool:
    ch = broker.peek(thread_id)
    if ch is None or ch.active_run_id != run_id or ch.cancel_token is None:
        return False
    ch.cancel_token.cancel()
    return True


def _user_message_events(message_id: str, text: str) -> list[Any]:
    return [
        TextMessageStartEvent(message_id=message_id, role="user"),
        TextMessageContentEvent(message_id=message_id, delta=text),
        TextMessageEndEvent(message_id=message_id),
    ]


async def _execute(ch: ThreadChannel, run_id: str, text: str, message_id: str) -> None:
    user_message = UserMessage(id=message_id, content=text)
    run_input = RunAgentInput(
        thread_id=ch.thread_id,
        run_id=run_id,
        messages=[user_message],
        state={},
        tools=[],
        context=[],
        forwarded_props={},
    )
    # With a `conversation_store`, the adapter loads the stored conversation for `conversation_id`,
    # appends the new turn from the run input, runs the agent, and saves what the run added (before
    # `on_complete` is called). The server therefore owns the history and every tab shares it.
    adapter = AGUIAdapter(agent=agent, run_input=run_input, conversation_store=repo.store)
    title = text.strip().splitlines()[0][:60]
    saved_history: list[ModelMessage] | None = None

    async def refresh_history() -> None:
        # Only becomes `ch.history` once the run is over: until then, tabs that join get the previous
        # history plus a replay of this run, which must not both contain it.
        nonlocal saved_history
        saved_history = await repo.load_history(ch.thread_id)
        await repo.title_if_untitled(ch.thread_id, title)

    async def on_complete(result: AgentRunResult[Any]) -> None:
        await refresh_history()  # already saved by the adapter

    async def on_cancel(cancelled: RunCancelled) -> None:
        # The adapter doesn't save stopped runs; keep the partial answer (marked `interrupted`).
        if cancelled.conversation is not None:
            await repo.store.save(cancelled.conversation)
        await refresh_history()

    async def on_failure(error: str) -> None:
        log.error("Agent run %s failed: %s", run_id, error)
        try:
            # The adapter doesn't save failed runs; keep the user's message so it isn't lost.
            await repo.save_user_message(ch.thread_id, user_message)
            await refresh_history()
        except Exception:
            log.exception("Could not save the user message of failed run %s", run_id)

    user_announced = False
    try:
        async for event in adapter.run_stream(
            conversation_id=ch.thread_id,
            cancellation_token=ch.cancel_token,
            on_complete=on_complete,
            on_cancel=on_cancel,
        ):
            if isinstance(event, RunErrorEvent):
                await on_failure(event.message)
                event = RunErrorEvent(message=RUN_FAILED_MESSAGE)
            ch.publish(event)
            if not user_announced and event.type == EventType.RUN_STARTED:
                # The adapter only streams the assistant side; broadcast the user's message so that
                # tabs other than the sender see it immediately too.
                for user_event in _user_message_events(message_id, text):
                    ch.publish(user_event)
                user_announced = True
    except Exception as e:  # adapter normally turns errors into RUN_ERROR itself; this is a safety net
        log.exception("Agent run %s failed", run_id)
        await on_failure(str(e) or type(e).__name__)
        ch.publish(RunErrorEvent(message=RUN_FAILED_MESSAGE))
    finally:
        if saved_history is not None:
            ch.history = saved_history
        ch.active_run_id = None
        ch.cancel_token = None
        ch.task = None
        # Re-sync every tab to the canonical persisted history (and its message ids).
        ch.publish(ch.snapshot())
