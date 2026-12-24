"""A SQLite-backed Pydantic AI `ConversationStore`.

The store keeps each conversation as an append-only log of messages (`conversation_entries`, each
pointing at its parent) plus one `conversation_records` row pointing at the newest entry (`head_id`).
`ConversationStore` itself works out what's new on a save, branches, forks, etc. This module only
implements the storage primitives, using SQLAlchemy Core on aiosqlite.

Concurrency: every write is a single transaction guarded by the record's `revision`
(compare-and-swap via `UPDATE ... WHERE revision = :expected`), so concurrent writers raise
`ConversationConflict` instead of overwriting each other.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import TypeAdapter
from pydantic_ai.conversation_store import (
    ConversationConflict,
    ConversationDetails,
    ConversationEntry,
    ConversationRecord,
    ConversationStore,
)
from pydantic_ai.messages import ModelMessage
from pydantic_ai.tools import DeferredToolRequests
from pydantic_ai.usage import RunUsage
from sqlalchemy import Row, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

_message_ta: TypeAdapter[ModelMessage] = TypeAdapter(ModelMessage)
_usage_ta: TypeAdapter[RunUsage] = TypeAdapter(RunUsage)
_deferred_ta: TypeAdapter[DeferredToolRequests] = TypeAdapter(DeferredToolRequests)

_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS conversation_records (
        conversation_id TEXT PRIMARY KEY,
        head_id TEXT,
        usage TEXT NOT NULL,
        deferred_tool_requests TEXT,
        scope TEXT,
        forked_from TEXT,
        forked_at TEXT,
        title TEXT,
        metadata TEXT,
        branches TEXT NOT NULL DEFAULT '[]',
        revision TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        format_version INTEGER NOT NULL DEFAULT 1
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_records_scope_updated ON conversation_records (scope, updated_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS conversation_entries (
        id TEXT PRIMARY KEY,
        parent_id TEXT,
        kind TEXT NOT NULL DEFAULT 'message',
        message TEXT NOT NULL
    )
    """,
]

_RECORD_COLUMNS = (
    "conversation_id, head_id, usage, deferred_tool_requests, scope, forked_from, forked_at, "
    "title, metadata, branches, revision, updated_at, format_version"
)


def _record_params(record: ConversationRecord) -> dict[str, Any]:
    return {
        "conversation_id": record.conversation_id,
        "head_id": record.head_id,
        "usage": _usage_ta.dump_json(record.usage).decode(),
        "deferred_tool_requests": (
            _deferred_ta.dump_json(record.deferred_tool_requests).decode()
            if record.deferred_tool_requests is not None
            else None
        ),
        "scope": record.scope,
        "forked_from": record.forked_from,
        "forked_at": record.forked_at,
        "title": record.title,
        "metadata": json.dumps(record.metadata) if record.metadata is not None else None,
        "branches": json.dumps(record.branches),
        "revision": record.revision,
        "updated_at": record.updated_at.isoformat(),
        "format_version": record.format_version,
    }


def _record_from_row(row: Row[Any]) -> ConversationRecord:
    m = row._mapping
    return ConversationRecord(
        conversation_id=m["conversation_id"],
        head_id=m["head_id"],
        usage=_usage_ta.validate_json(m["usage"]),
        deferred_tool_requests=(
            _deferred_ta.validate_json(m["deferred_tool_requests"]) if m["deferred_tool_requests"] else None
        ),
        scope=m["scope"],
        forked_from=m["forked_from"],
        forked_at=m["forked_at"],
        title=m["title"],
        metadata=json.loads(m["metadata"]) if m["metadata"] is not None else None,
        branches=json.loads(m["branches"]),
        revision=m["revision"],
        updated_at=datetime.fromisoformat(m["updated_at"]),
        format_version=m["format_version"],
    )


def _entry_from_row(row: Row[Any]) -> ConversationEntry:
    m = row._mapping
    return ConversationEntry(
        id=m["id"], parent_id=m["parent_id"], kind=m["kind"], message=_message_ta.validate_json(m["message"])
    )


class SqliteConversationStore(ConversationStore):
    """`ConversationStore` on SQLite. Deleting a conversation also deletes the entries no other
    conversation (fork or branch) still reaches."""

    def __init__(self, url: str | AsyncEngine) -> None:
        self.engine = create_async_engine(url) if isinstance(url, str) else url

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            for ddl in _SCHEMA:
                await conn.execute(text(ddl))

    async def close(self) -> None:
        await self.engine.dispose()

    # --- reads --------------------------------------------------------------------------------------

    async def read_record(self, conversation_id: str) -> ConversationRecord | None:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    text(f"SELECT {_RECORD_COLUMNS} FROM conversation_records WHERE conversation_id = :id"),
                    {"id": conversation_id},
                )
            ).first()
        return _record_from_row(row) if row is not None else None

    async def read_records(self, *, scope: str | None = None, limit: int | None = None) -> Sequence[ConversationRecord]:
        sql = f"SELECT {_RECORD_COLUMNS} FROM conversation_records"
        params: dict[str, Any] = {}
        if scope is not None:
            sql += " WHERE scope = :scope"
            params["scope"] = scope
        sql += " ORDER BY updated_at DESC"
        if limit is not None:
            sql += " LIMIT :limit"
            params["limit"] = limit
        async with self.engine.connect() as conn:
            rows = (await conn.execute(text(sql), params)).all()
        return [_record_from_row(r) for r in rows]

    async def read_entry(self, entry_id: str) -> ConversationEntry:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT id, parent_id, kind, message FROM conversation_entries WHERE id = :id"),
                    {"id": entry_id},
                )
            ).first()
        if row is None:
            raise LookupError(entry_id)
        return _entry_from_row(row)

    async def read_history(self, head_id: str | None, *, limit: int | None = None) -> list[ConversationEntry]:
        """Walk the parent chain in one recursive query instead of one query per entry."""
        if head_id is None:
            return []
        sql = """
            WITH RECURSIVE chain(id, parent_id, kind, message, depth) AS (
                SELECT id, parent_id, kind, message, 0 FROM conversation_entries WHERE id = :head
                UNION ALL
                SELECT e.id, e.parent_id, e.kind, e.message, c.depth + 1
                FROM conversation_entries e JOIN chain c ON e.id = c.parent_id
                WHERE :limit IS NULL OR c.depth + 1 < :limit
            )
            SELECT id, parent_id, kind, message, depth FROM chain ORDER BY depth DESC
        """
        async with self.engine.connect() as conn:
            rows = (await conn.execute(text(sql), {"head": head_id, "limit": limit})).all()
        if limit == 0:
            return []
        if not rows:
            raise LookupError(head_id)
        entries = [_entry_from_row(r) for r in rows]
        # A missing ancestor (released by a concurrent delete) shows up as a chain that stops early.
        if entries[0].parent_id is not None and (limit is None or len(entries) < limit):
            raise LookupError(entries[0].parent_id)
        return entries

    # --- writes -------------------------------------------------------------------------------------

    async def write_record(
        self,
        record: ConversationRecord,
        *,
        new_entries: Sequence[ConversationEntry] = (),
        expected_revision: str | None,
    ) -> None:
        params = _record_params(record)
        try:
            async with self.engine.begin() as conn:
                if expected_revision is None:
                    # New conversation: the primary key makes a concurrent create (or an existing one) conflict.
                    await conn.execute(
                        text(
                            f"INSERT INTO conversation_records ({_RECORD_COLUMNS}) VALUES ("
                            ":conversation_id, :head_id, :usage, :deferred_tool_requests, :scope, :forked_from, "
                            ":forked_at, :title, :metadata, :branches, :revision, :updated_at, :format_version)"
                        ),
                        params,
                    )
                else:
                    # Compare-and-swap on revision. `title` and `metadata` are left alone: they belong to
                    # `write_details`, so a save that read the record before an update doesn't undo it.
                    result = await conn.execute(
                        text(
                            "UPDATE conversation_records SET head_id = :head_id, usage = :usage, "
                            "deferred_tool_requests = :deferred_tool_requests, scope = :scope, "
                            "forked_from = :forked_from, forked_at = :forked_at, branches = :branches, "
                            "revision = :revision, updated_at = :updated_at, format_version = :format_version "
                            "WHERE conversation_id = :conversation_id AND revision = :expected_revision"
                        ),
                        {**params, "expected_revision": expected_revision},
                    )
                    if result.rowcount != 1:
                        raise ConversationConflict(record.conversation_id)
                if new_entries:
                    await conn.execute(
                        text(
                            "INSERT INTO conversation_entries (id, parent_id, kind, message) "
                            "VALUES (:id, :parent_id, :kind, :message)"
                        ),
                        [
                            {
                                "id": e.id,
                                "parent_id": e.parent_id,
                                "kind": e.kind,
                                "message": _message_ta.dump_json(e.message).decode(),
                            }
                            for e in new_entries
                        ],
                    )
                # Checked after our writes took SQLite's write lock, so a concurrent delete can't race it.
                if record.head_id is not None and not await self._entry_exists(conn, record.head_id):
                    raise ConversationConflict(record.conversation_id)
        except IntegrityError as e:
            raise ConversationConflict(record.conversation_id) from e

    async def write_details(
        self,
        conversation_id: str,
        details: ConversationDetails,
        *,
        expected_revision: str,
        expected: ConversationDetails | None = None,
    ) -> ConversationRecord:
        sets: list[str] = []
        params: dict[str, Any] = {"id": conversation_id, "rev": expected_revision}
        if "title" in details:
            sets.append("title = :title")
            params["title"] = details["title"]
        if "metadata" in details:
            sets.append("metadata = :metadata")
            params["metadata"] = json.dumps(details["metadata"]) if details["metadata"] is not None else None
        where = ["conversation_id = :id", "revision = :rev"]
        for key, value in (expected or {}).items():
            if key == "title":
                where.append("title IS :exp_title")
                params["exp_title"] = value
            elif key == "metadata":
                where.append("metadata IS :exp_metadata")
                params["exp_metadata"] = json.dumps(value) if value is not None else None
            else:  # pragma: no cover
                raise NotImplementedError(key)
        async with self.engine.begin() as conn:
            if sets:
                result = await conn.execute(
                    text(f"UPDATE conversation_records SET {', '.join(sets)} WHERE {' AND '.join(where)}"), params
                )
                if result.rowcount != 1:
                    raise ConversationConflict(conversation_id)
            row = (
                await conn.execute(
                    text(f"SELECT {_RECORD_COLUMNS} FROM conversation_records WHERE conversation_id = :id"),
                    {"id": conversation_id},
                )
            ).first()
        if row is None:
            raise ConversationConflict(conversation_id)
        return _record_from_row(row)

    async def delete_record(self, conversation_id: str, *, expected_revision: str) -> None:
        async with self.engine.begin() as conn:
            result = await conn.execute(
                text("DELETE FROM conversation_records WHERE conversation_id = :id AND revision = :rev"),
                {"id": conversation_id, "rev": expected_revision},
            )
            if result.rowcount != 1:
                raise ConversationConflict(conversation_id)
            # Release the entries no remaining conversation's history (head or kept branch) reaches.
            await conn.execute(
                text(
                    """
                    WITH RECURSIVE reach(id) AS (
                        SELECT head_id FROM conversation_records WHERE head_id IS NOT NULL
                        UNION
                        SELECT j.value FROM conversation_records r, json_each(r.branches) j
                        UNION
                        SELECT e.parent_id FROM conversation_entries e JOIN reach ON e.id = reach.id
                        WHERE e.parent_id IS NOT NULL
                    )
                    DELETE FROM conversation_entries WHERE id NOT IN (SELECT id FROM reach)
                    """
                )
            )

    @staticmethod
    async def _entry_exists(conn: AsyncConnection, entry_id: str) -> bool:
        row = (
            await conn.execute(text("SELECT 1 FROM conversation_entries WHERE id = :id"), {"id": entry_id})
        ).first()
        return row is not None
