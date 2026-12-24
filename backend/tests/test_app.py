"""The app's own wiring: threadcast on top of the SQLite store. Streaming is tested in threadcast."""

from collections.abc import AsyncIterator

from pydantic_ai.models.function import AgentInfo, FunctionModel
from threadcast import ThreadHub

from app.agent import agent
from app.main import app, store


async def _answer(messages, info: AgentInfo) -> AsyncIterator[str]:
    yield "answer"


async def _fail(messages, info: AgentInfo) -> AsyncIterator[str]:
    yield "partial "
    raise RuntimeError("boom")


async def _run(hub: ThreadHub, thread_id: str, text: str, model) -> list[tuple[str, str]]:
    """Run to the end, then read the thread back from the database as a restarted server would."""
    with agent.override(model=FunctionModel(stream_function=model)):
        await hub.start_run(thread_id, text)
        await (await hub.channel(thread_id)).task
    snapshot = (await ThreadHub(agent, store).channel(thread_id)).snapshot()
    return [(m.role, m.content) for m in snapshot.messages]


async def test_threads_are_persisted_in_sqlite():
    async with app.router.lifespan_context(app):
        hub = ThreadHub(agent, store)
        thread = await hub.create_thread()

        assert await _run(hub, thread.id, "first", _fail) == [("user", "first")]
        assert await _run(hub, thread.id, "second", _answer) == [
            ("user", "first"),
            ("user", "second"),
            ("assistant", "answer"),
        ]
        assert [t.title for t in await hub.list_threads()] == ["first"]

        assert await hub.delete_thread(thread.id)
        assert await hub.list_threads() == []
