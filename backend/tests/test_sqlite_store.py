"""Contract tests for the SQLite ConversationStore backend."""

import tempfile

import pytest
from pydantic_ai import Agent
from pydantic_ai.conversation import Conversation
from pydantic_ai.conversation_store import ConversationConflict, InMemoryConversationStore
from pydantic_ai.models.test import TestModel

from app.store.sqlite_store import SqliteConversationStore

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def store():
    s = SqliteConversationStore(f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/store.db")
    await s.init()
    yield s
    await s.close()


agent = Agent(TestModel(custom_output_text="ok"))


async def run_turn(store, conversation_id: str, prompt: str):
    conversation = await store.load(conversation_id) or Conversation(messages=[], conversation_id=conversation_id)
    result = await agent.run(prompt, conversation=conversation)
    await store.save(result)
    return result


async def test_save_load_roundtrip_appends_only_new(store):
    await run_turn(store, "c1", "hi")
    await run_turn(store, "c1", "again")
    loaded = await store.load("c1")
    assert len(loaded.messages) == 4
    assert loaded.usage.requests == 2
    entries = await store.load_entries("c1")
    assert [e.parent_id for e in entries[1:]] == [e.id for e in entries[:-1]]  # one linked chain
    assert len((await store.load("c1", limit=1)).messages) == 1


async def test_matches_in_memory_store(store):
    mem = InMemoryConversationStore()
    for s in (store, mem):
        await run_turn(s, "c", "one")
        await run_turn(s, "c", "two")
    a, b = await store.load("c"), await mem.load("c")

    def shape(conversation):  # runs differ in timestamps/run ids, not in structure or content
        return [(m.kind, [(p.part_kind, getattr(p, "content", None)) for p in m.parts]) for m in conversation.messages]

    assert shape(a) == shape(b)
    assert a.usage == b.usage


async def test_stale_revision_conflicts(store):
    await run_turn(store, "c2", "hi")
    stale = await store.load("c2")
    await run_turn(store, "c2", "someone else")
    result = await agent.run("late", conversation=stale)
    with pytest.raises(ConversationConflict):
        await store.save(result)


async def test_title_update_survives_save_and_lists(store):
    await run_turn(store, "c3", "hi")
    await store.update("c3", title="My chat", expected_title=None)
    with pytest.raises(ConversationConflict):
        await store.update("c3", title="Other", expected_title=None)  # never replaces a set title
    await run_turn(store, "c3", "more")
    records = await store.list_conversations()
    assert records[0].conversation_id == "c3" and records[0].title == "My chat"


async def test_scope_isolation(store):
    conversation = Conversation(messages=[], conversation_id="c4")
    result = await agent.run("hi", conversation=conversation)
    await store.save(result, scope="alice")
    assert await store.load("c4", scope="bob") is None
    assert await store.load("c4", scope="alice") is not None
    assert [r.conversation_id for r in await store.list_conversations(scope="alice")] == ["c4"]


async def test_fork_shares_entries_and_delete_releases_unreachable(store):
    await run_turn(store, "src", "hi")
    fork = await store.fork("src", at=2, new_conversation_id="fork")
    assert len(fork.messages) == 2
    await store.delete("src")
    assert await store.load("src") is None
    # the fork still reaches the shared entries
    assert len((await store.load("fork")).messages) == 2
    await store.delete("fork")
    async with store.engine.connect() as conn:
        from sqlalchemy import text

        assert (await conn.execute(text("SELECT COUNT(*) FROM conversation_entries"))).scalar() == 0
