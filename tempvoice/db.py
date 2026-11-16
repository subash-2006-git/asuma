"""Persistence layer: Postgres (Neon) when DATABASE_URL is set, otherwise local SQLite.

All SQL is written with `?` placeholders; the Postgres backend converts them to $1, $2...
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger("tempvoice.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_config (
    guild_id           BIGINT PRIMARY KEY,
    trigger_channel_id BIGINT,
    category_id        BIGINT,
    default_user_limit INTEGER NOT NULL DEFAULT 0,
    cleanup_delay      INTEGER NOT NULL DEFAULT 10,
    enabled            INTEGER NOT NULL DEFAULT 1,
    ownership_mode     TEXT    NOT NULL DEFAULT 'transfer'
);
CREATE TABLE IF NOT EXISTS temporary_channels (
    channel_id   BIGINT PRIMARY KEY,
    guild_id     BIGINT NOT NULL,
    owner_id     BIGINT NOT NULL,
    channel_name TEXT    NOT NULL,
    user_limit   INTEGER NOT NULL DEFAULT 0,
    is_locked    INTEGER NOT NULL DEFAULT 0,
    is_hidden    INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_tc_guild ON temporary_channels(guild_id);
CREATE TABLE IF NOT EXISTS channel_permissions (
    id              {autoid},
    channel_id      BIGINT NOT NULL,
    member_id       BIGINT NOT NULL,
    permission_type TEXT   NOT NULL,
    UNIQUE (channel_id, member_id)
);
CREATE TABLE IF NOT EXISTS user_settings (
    guild_id     BIGINT NOT NULL,
    user_id      BIGINT NOT NULL,
    channel_name TEXT,
    user_limit   INTEGER,
    bitrate      INTEGER,
    is_locked    INTEGER,
    is_hidden    INTEGER,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS user_permissions (
    guild_id        BIGINT NOT NULL,
    user_id         BIGINT NOT NULL,
    member_id       BIGINT NOT NULL,
    permission_type TEXT   NOT NULL,
    PRIMARY KEY (guild_id, user_id, member_id)
);
CREATE TABLE IF NOT EXISTS panel_settings (
    guild_id         BIGINT PRIMARY KEY,
    panel_channel_id BIGINT,
    title            TEXT,
    description      TEXT
);
CREATE TABLE IF NOT EXISTS admins (
    guild_id   BIGINT NOT NULL,
    user_id    BIGINT NOT NULL,
    added_by   BIGINT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS exclusions (
    guild_id    BIGINT NOT NULL,
    target_id   BIGINT NOT NULL,
    target_type TEXT   NOT NULL,
    added_by    BIGINT NOT NULL,
    created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, target_id, target_type)
);
CREATE TABLE IF NOT EXISTS moderation_logs (
    id            {autoid},
    guild_id      BIGINT NOT NULL,
    moderator_id  BIGINT NOT NULL,
    action        TEXT   NOT NULL,
    target_count  INTEGER NOT NULL,
    success_count INTEGER NOT NULL,
    failure_count INTEGER NOT NULL,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

CONFIG_FIELDS = {"trigger_channel_id", "category_id", "default_user_limit",
                 "cleanup_delay", "enabled", "ownership_mode"}
CHANNEL_FIELDS = {"owner_id", "channel_name", "user_limit", "is_locked", "is_hidden"}
PREF_FIELDS = {"channel_name", "user_limit", "bitrate", "is_locked", "is_hidden"}
MAX_SAVED_PERMS = 50
PANEL_FIELDS = {"panel_channel_id", "title", "description"}


class _SqliteBackend:
    def __init__(self, path: str):
        self.path = path
        self.db = None

    async def connect(self) -> None:
        import aiosqlite
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA journal_mode=WAL")
        await self.db.executescript(SCHEMA.format(autoid="INTEGER PRIMARY KEY AUTOINCREMENT"))
        await self.db.commit()

    async def close(self) -> None:
        if self.db:
            await self.db.close()

    async def execute(self, sql: str, args=()) -> None:
        await self.db.execute(sql, args)
        await self.db.commit()

    async def fetchrow(self, sql: str, args=()):
        async with self.db.execute(sql, args) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def fetch(self, sql: str, args=()):
        async with self.db.execute(sql, args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def execute_many(self, statements: list[tuple[str, tuple]]) -> None:
        for sql, args in statements:
            await self.db.execute(sql, args)
        await self.db.commit()


class _PostgresBackend:
    def __init__(self, url: str):
        self.url = url
        self.pool = None

    @staticmethod
    def _q(sql: str) -> str:
        n = 0

        def repl(_):
            nonlocal n
            n += 1
            return f"${n}"
        return re.sub(r"\?", repl, sql)

    async def connect(self) -> None:
        import asyncio
        import asyncpg
        from urllib.parse import urlsplit, urlunsplit
        # Neon URLs carry libpq-only params (sslmode, channel_binding) that asyncpg handles
        # badly (connect hangs). Strip the query and request TLS explicitly instead.
        parts = urlsplit(self.url)
        dsn = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        # statement_cache_size=0 keeps this compatible with Neon's pooled (pgbouncer) endpoint.
        # Short inactive lifetime avoids using connections Neon has suspended.
        self.pool = await asyncio.wait_for(asyncpg.create_pool(
            dsn, ssl="require", min_size=1, max_size=5, statement_cache_size=0,
            max_inactive_connection_lifetime=60, command_timeout=15), timeout=60)
        await self.pool.execute(SCHEMA.format(autoid="BIGSERIAL PRIMARY KEY"))

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    async def _retry(self, fn):
        """Run a DB call, surviving Neon suspending idle connections.

        A dead connection either raises immediately or hangs until command_timeout. Both are retried
        on a fresh connection (stale ones are expired first) instead of failing the user's action.
        """
        import asyncio
        import time
        import asyncpg
        retryable = (asyncpg.PostgresConnectionError, asyncpg.InterfaceError,
                     ConnectionResetError, OSError, asyncio.TimeoutError)
        for attempt in range(3):
            started = time.monotonic()
            try:
                result = await fn()
                took = time.monotonic() - started
                if took > 3:
                    log.warning("slow database call: %.1fs (Neon waking up?)", took)
                return result
            except retryable as e:
                log.warning("database call failed (attempt %d/3): %s: %s",
                            attempt + 1, type(e).__name__, e)
                if attempt == 2:
                    raise
                try:
                    await self.pool.expire_connections()
                except Exception:
                    pass
                await asyncio.sleep(0.5 * (attempt + 1))

    async def execute(self, sql: str, args=()) -> None:
        await self._retry(lambda: self.pool.execute(self._q(sql), *args))

    async def fetchrow(self, sql: str, args=()):
        row = await self._retry(lambda: self.pool.fetchrow(self._q(sql), *args))
        return dict(row) if row else None

    async def fetch(self, sql: str, args=()):
        rows = await self._retry(lambda: self.pool.fetch(self._q(sql), *args))
        return [dict(r) for r in rows]

    async def execute_many(self, statements: list[tuple[str, tuple]]) -> None:
        async def run():
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    for sql, args in statements:
                        await conn.execute(self._q(sql), *args)
        await self._retry(run)


class Database:
    def __init__(self, path: str = "tempvoice.db", url: str | None = None):
        self.b = _PostgresBackend(url) if url else _SqliteBackend(path)

    async def connect(self) -> None:
        await self.b.connect()
        log.info("database ready (%s)", "postgres" if isinstance(self.b, _PostgresBackend) else "sqlite")

    async def close(self) -> None:
        await self.b.close()

    # ---- guild config -------------------------------------------------
    async def get_config(self, guild_id: int) -> dict | None:
        return await self.b.fetchrow("SELECT * FROM guild_config WHERE guild_id=?", (guild_id,))

    async def upsert_config(self, guild_id: int, **fields) -> None:
        assert set(fields) <= CONFIG_FIELDS
        stmts = [("INSERT INTO guild_config(guild_id) VALUES (?) ON CONFLICT DO NOTHING", (guild_id,))]
        if fields:
            sets = ", ".join(f"{k}=?" for k in fields)
            stmts.append((f"UPDATE guild_config SET {sets} WHERE guild_id=?", (*fields.values(), guild_id)))
        await self.b.execute_many(stmts)

    async def delete_guild(self, guild_id: int) -> None:
        await self.b.execute_many([
            ("DELETE FROM channel_permissions WHERE channel_id IN "
             "(SELECT channel_id FROM temporary_channels WHERE guild_id=?)", (guild_id,)),
            ("DELETE FROM temporary_channels WHERE guild_id=?", (guild_id,)),
            ("DELETE FROM guild_config WHERE guild_id=?", (guild_id,)),
        ])

    # ---- temporary channels -------------------------------------------
    async def add_channel(self, channel_id: int, guild_id: int, owner_id: int,
                          name: str, user_limit: int) -> None:
        await self.b.execute(
            "INSERT INTO temporary_channels(channel_id, guild_id, owner_id, channel_name, user_limit) "
            "VALUES (?,?,?,?,?)", (channel_id, guild_id, owner_id, name, user_limit))

    async def get_channel(self, channel_id: int) -> dict | None:
        return await self.b.fetchrow("SELECT * FROM temporary_channels WHERE channel_id=?", (channel_id,))

    async def list_channels(self) -> list[dict]:
        return await self.b.fetch("SELECT * FROM temporary_channels")

    async def count_channels(self, guild_id: int) -> int:
        row = await self.b.fetchrow(
            "SELECT COUNT(*) AS n FROM temporary_channels WHERE guild_id=?", (guild_id,))
        return int(row["n"])

    async def update_channel(self, channel_id: int, **fields) -> None:
        assert fields and set(fields) <= CHANNEL_FIELDS
        sets = ", ".join(f"{k}=?" for k in fields)
        await self.b.execute(f"UPDATE temporary_channels SET {sets} WHERE channel_id=?",
                             (*fields.values(), channel_id))

    async def delete_channel(self, channel_id: int) -> None:
        await self.b.execute_many([
            ("DELETE FROM channel_permissions WHERE channel_id=?", (channel_id,)),
            ("DELETE FROM temporary_channels WHERE channel_id=?", (channel_id,)),
        ])

    # ---- permit / reject ----------------------------------------------
    async def set_permission(self, channel_id: int, member_id: int, kind: str) -> None:
        await self.b.execute(
            "INSERT INTO channel_permissions(channel_id, member_id, permission_type) VALUES (?,?,?) "
            "ON CONFLICT(channel_id, member_id) DO UPDATE SET permission_type=excluded.permission_type",
            (channel_id, member_id, kind))

    async def clear_permission(self, channel_id: int, member_id: int) -> None:
        await self.b.execute("DELETE FROM channel_permissions WHERE channel_id=? AND member_id=?",
                             (channel_id, member_id))

    async def get_permissions(self, channel_id: int) -> list[dict]:
        return await self.b.fetch("SELECT * FROM channel_permissions WHERE channel_id=?", (channel_id,))

    # ---- saved per-user preferences (restored when the user creates a new room) ----
    async def get_pref(self, guild_id: int, user_id: int) -> dict | None:
        return await self.b.fetchrow(
            "SELECT * FROM user_settings WHERE guild_id=? AND user_id=?", (guild_id, user_id))

    async def upsert_pref(self, guild_id: int, user_id: int, **fields) -> None:
        assert fields and set(fields) <= PREF_FIELDS
        sets = ", ".join(f"{k}=?" for k in fields)
        await self.b.execute_many([
            ("INSERT INTO user_settings(guild_id, user_id) VALUES (?,?) ON CONFLICT DO NOTHING",
             (guild_id, user_id)),
            (f"UPDATE user_settings SET {sets} WHERE guild_id=? AND user_id=?",
             (*fields.values(), guild_id, user_id)),
        ])

    async def get_user_perms(self, guild_id: int, user_id: int) -> list[dict]:
        return await self.b.fetch(
            "SELECT member_id, permission_type FROM user_permissions WHERE guild_id=? AND user_id=?",
            (guild_id, user_id))

    async def set_user_perm(self, guild_id: int, user_id: int, member_id: int, kind: str) -> None:
        count = await self.b.fetchrow(
            "SELECT COUNT(*) AS n FROM user_permissions WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        if int(count["n"]) >= MAX_SAVED_PERMS:
            return
        await self.b.execute(
            "INSERT INTO user_permissions(guild_id, user_id, member_id, permission_type) VALUES (?,?,?,?) "
            "ON CONFLICT(guild_id, user_id, member_id) DO UPDATE SET permission_type=excluded.permission_type",
            (guild_id, user_id, member_id, kind))

    async def clear_prefs(self, guild_id: int, user_id: int) -> None:
        await self.b.execute_many([
            ("DELETE FROM user_settings WHERE guild_id=? AND user_id=?", (guild_id, user_id)),
            ("DELETE FROM user_permissions WHERE guild_id=? AND user_id=?", (guild_id, user_id)),
        ])

    # ---- control panel settings (channel + editable embed text) ----------
    async def get_panel(self, guild_id: int) -> dict | None:
        return await self.b.fetchrow("SELECT * FROM panel_settings WHERE guild_id=?", (guild_id,))

    async def upsert_panel(self, guild_id: int, **fields) -> None:
        assert fields and set(fields) <= PANEL_FIELDS
        sets = ", ".join(f"{k}=?" for k in fields)
        await self.b.execute_many([
            ("INSERT INTO panel_settings(guild_id) VALUES (?) ON CONFLICT DO NOTHING", (guild_id,)),
            (f"UPDATE panel_settings SET {sets} WHERE guild_id=?", (*fields.values(), guild_id)),
        ])
