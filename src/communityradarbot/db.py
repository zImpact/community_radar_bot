import asyncpg
from pypika import Parameter, Query, Table
from pypika import functions as fn

from communityradarbot.models import CommentEvent


def _to_pg_placeholders(sql: str) -> str:
    parts = sql.split("?")
    out = parts[0]
    for idx, part in enumerate(parts[1:], start=1):
        out += f"${idx}{part}"
    return out


class CommentEventRepository:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self._pool: asyncpg.Pool | None = None
        self._table = Table("comment_events")
        insert_placeholders = [Parameter("?")] * 7
        base_insert = (
            Query.into(self._table)
            .columns(
                "source",
                "origin_id",
                "comment_id",
                "author",
                "text",
                "url",
                "created_at",
            )
            .insert(*insert_placeholders)
            .get_sql()
        )
        self._insert_sql = (
            _to_pg_placeholders(base_insert)
            + " ON CONFLICT (source, comment_id) DO NOTHING RETURNING id"
        )
        self._count_sql = Query.from_(self._table).select(fn.Count("*")).get_sql()

    async def connect(self) -> None:
        if self._pool is not None:
            return
        self._pool = await asyncpg.create_pool(self.database_url)
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS comment_events (
                    id SERIAL PRIMARY KEY,
                    source TEXT NOT NULL,
                    origin_id TEXT NOT NULL,
                    comment_id TEXT NOT NULL,
                    author TEXT,
                    text TEXT NOT NULL,
                    url TEXT,
                    created_at TIMESTAMPTZ NOT NULL
                );
                """
            )
            await conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_comment_unique
                    ON comment_events (source, comment_id);
                """
            )

    async def close(self) -> None:
        if self._pool is None:
            return
        await self._pool.close()
        self._pool = None

    async def register_if_new(self, event: CommentEvent) -> bool:
        return await self._insert(event)

    async def count(self) -> int:
        if self._pool is None:
            return 0
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(self._count_sql)
        return int(row[0]) if row else 0

    async def _insert(self, event: CommentEvent) -> bool:
        if self._pool is None:
            raise RuntimeError("Database pool is not initialised")
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                self._insert_sql,
                event.source.value,
                event.origin_id,
                event.comment_id,
                event.author,
                event.text,
                event.url,
                event.created_at,
            )
        return row is not None
