from datetime import datetime

from fastapi import APIRouter, Header, HTTPException, Query, status
from pydantic import BaseModel, Field
from sse_starlette import EventSourceResponse, ServerSentEvent

from ..settings import settings
from ..store import repo
from ..streaming.broker import ThreadNotFound, broker
from ..streaming.runner import RunInProgress, cancel_run, start_run

router = APIRouter(prefix="/api/threads", tags=["threads"])


class ThreadOut(BaseModel):
    id: str
    title: str
    updated_at: datetime
    active_run_id: str | None = None


class RunIn(BaseModel):
    message: str = Field(min_length=1, max_length=50_000)
    message_id: str | None = None


class RunOut(BaseModel):
    run_id: str


def _out(t: repo.Thread) -> ThreadOut:
    ch = broker.peek(t.id)
    return ThreadOut(id=t.id, title=t.title, updated_at=t.updated_at, active_run_id=ch and ch.active_run_id)


@router.get("")
async def list_threads() -> list[ThreadOut]:
    return [_out(t) for t in await repo.list_threads()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_thread() -> ThreadOut:
    return _out(await repo.create_thread())


@router.get("/{thread_id}")
async def get_thread(thread_id: str) -> ThreadOut:
    thread = await repo.get_thread(thread_id)
    if thread is None:
        raise HTTPException(404, "Thread not found")
    return _out(thread)


@router.delete("/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread(thread_id: str) -> None:
    broker.drop(thread_id)
    if not await repo.delete_thread(thread_id):
        raise HTTPException(404, "Thread not found")


# --- Command channel -------------------------------------------------------------------------------


@router.post("/{thread_id}/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_run(thread_id: str, body: RunIn) -> RunOut:
    """Start an agent run in the background. The response is NOT the stream: every tab (including
    this one) receives the run's events through `GET /events`."""
    if not body.message.strip():
        raise HTTPException(422, "Empty message")
    try:
        return RunOut(run_id=await start_run(thread_id, body.message, body.message_id))
    except ThreadNotFound:
        raise HTTPException(404, "Thread not found") from None
    except RunInProgress as e:
        raise HTTPException(409, f"A run is already in progress ({e.args[0]})") from None


@router.post("/{thread_id}/runs/{run_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel(thread_id: str, run_id: str) -> None:
    if not cancel_run(thread_id, run_id):
        raise HTTPException(404, "No such active run")


# --- Subscription channel --------------------------------------------------------------------------


@router.get("/{thread_id}/events")
async def events(
    thread_id: str,
    last_event_id: str | None = Header(default=None),
    resume_from: str | None = Query(default=None, alias="last_event_id"),
) -> EventSourceResponse:
    """Long-lived SSE stream of AG-UI events for a thread. Open one per tab.

    - Fresh connection: MESSAGES_SNAPSHOT of the persisted history, then the in-progress run (if any)
      replayed from RUN_STARTED, then live events.
    - Reconnection (the browser sends `Last-Event-ID`; a tab opening a new `EventSource`, which can't
      set headers, sends `?last_event_id=`): only the missed events, or a fresh snapshot if
      the gap is no longer buffered.
    - Pings are `ping` events rather than SSE comments, so clients can detect a dead connection.
    """
    try:
        ch = await broker.channel(thread_id)
    except ThreadNotFound:
        raise HTTPException(404, "Thread not found") from None

    # The header is newer than the URL when the browser reconnects by itself.
    sub = ch.subscribe(ch.parse_event_id(last_event_id or resume_from))

    async def stream():
        try:
            while True:
                item = await sub.queue.get()
                if item is None:  # evicted or thread deleted
                    break
                seq, event = item
                yield {"id": ch.event_id(seq), "data": event.model_dump_json(by_alias=True, exclude_none=True)}
        finally:
            ch.unsubscribe(sub)

    return EventSourceResponse(
        stream(),
        ping=settings.sse_ping_seconds,
        ping_message_factory=lambda: ServerSentEvent(event="ping", data="ping"),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
