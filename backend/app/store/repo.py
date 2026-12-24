"""Threads on top of the Pydantic AI `ConversationStore`.

A "thread" is simply a stored conversation: its `ConversationRecord` holds the title and timestamps,
and its entries hold the messages. The agent run itself loads and saves through the store (see
`streaming/runner.py`); this module only covers what the REST API needs around it.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from ag_ui.core import UserMessage
from pydantic_ai.conversation_store import ConversationConflict, ConversationRecord
from pydantic_ai.messages import ModelMessage
from pydantic_ai.ui.ag_ui import AGUIAdapter

from ..settings import settings
from .sqlite_store import SqliteConversationStore

DEFAULT_TITLE = "New chat"

store = SqliteConversationStore(settings.database_url)


@dataclass
class Thread:
    id: str
    title: str
    updated_at: datetime


def _thread(record: ConversationRecord) -> Thread:
    return Thread(id=record.conversation_id, title=record.title or DEFAULT_TITLE, updated_at=record.updated_at)


async def init_db() -> None:
    await store.init()


async def list_threads() -> list[Thread]:
    return [_thread(r) for r in await store.list_conversations()]


async def get_thread(thread_id: str) -> Thread | None:
    record = await store.read_record(thread_id)
    return _thread(record) if record is not None else None


async def create_thread() -> Thread:
    """Create an empty stored conversation, so the thread exists (and lists) before its first message."""
    record = ConversationRecord(conversation_id=str(uuid.uuid4()), head_id=None)
    await store.write_record(record, expected_revision=None)
    return _thread(record)


async def delete_thread(thread_id: str) -> bool:
    if await store.read_record(thread_id) is None:
        return False
    await store.delete(thread_id)
    return True


async def load_history(thread_id: str) -> list[ModelMessage] | None:
    conversation = await store.load(thread_id)
    return list(conversation.messages) if conversation is not None else None


async def save_user_message(thread_id: str, message: UserMessage) -> None:
    """Append a user message on its own, unless the conversation already has it."""
    conversation = await store.load(thread_id)
    if conversation is None or any(m.id == message.id for m in AGUIAdapter.dump_messages(conversation.messages)):
        return
    conversation.messages.extend(AGUIAdapter.load_messages([message]))
    await store.save(conversation)


async def title_if_untitled(thread_id: str, title: str) -> None:
    """Title the thread after its first message, never replacing a title already set."""
    try:
        await store.update(thread_id, title=title, expected_title=None)
    except ConversationConflict:
        pass
