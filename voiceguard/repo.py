"""Persistence for VoiceGuard (admins, exclusions, moderation logs). Every query is scoped by guild_id."""
from __future__ import annotations

MEMBER, ROLE = "MEMBER", "ROLE"


class Repository:
    def __init__(self, db):
        self.b = db.b  # backend from tempvoice.db.Database (SQLite locally, Postgres on Neon)

    # ---- admins -------------------------------------------------------
    async def is_admin(self, guild_id: int, user_id: int) -> bool:
        row = await self.b.fetchrow("SELECT 1 AS x FROM admins WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        return row is not None

    async def add_admin(self, guild_id: int, user_id: int, added_by: int) -> bool:
        """Returns False if the user was already an admin."""
        if await self.is_admin(guild_id, user_id):
            return False
        await self.b.execute(
            "INSERT INTO admins(guild_id, user_id, added_by) VALUES (?,?,?) ON CONFLICT DO NOTHING",
            (guild_id, user_id, added_by))
        return True

    async def remove_admin(self, guild_id: int, user_id: int) -> bool:
        if not await self.is_admin(guild_id, user_id):
            return False
        await self.b.execute("DELETE FROM admins WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        return True

    async def list_admins(self, guild_id: int) -> list[int]:
        rows = await self.b.fetch("SELECT user_id FROM admins WHERE guild_id=? ORDER BY created_at", (guild_id,))
        return [r["user_id"] for r in rows]

    # ---- exclusions ---------------------------------------------------
    async def _has_exclusion(self, guild_id: int, target_id: int, target_type: str) -> bool:
        row = await self.b.fetchrow(
            "SELECT 1 AS x FROM exclusions WHERE guild_id=? AND target_id=? AND target_type=?",
            (guild_id, target_id, target_type))
        return row is not None

    async def add_exclusion(self, guild_id: int, target_id: int, target_type: str, added_by: int) -> bool:
        assert target_type in (MEMBER, ROLE)
        if await self._has_exclusion(guild_id, target_id, target_type):
            return False
        await self.b.execute(
            "INSERT INTO exclusions(guild_id, target_id, target_type, added_by) VALUES (?,?,?,?) "
            "ON CONFLICT DO NOTHING", (guild_id, target_id, target_type, added_by))
        return True

    async def remove_exclusion(self, guild_id: int, target_id: int, target_type: str) -> bool:
        assert target_type in (MEMBER, ROLE)
        if not await self._has_exclusion(guild_id, target_id, target_type):
            return False
        await self.b.execute(
            "DELETE FROM exclusions WHERE guild_id=? AND target_id=? AND target_type=?",
            (guild_id, target_id, target_type))
        return True

    async def get_exclusions(self, guild_id: int) -> tuple[set[int], set[int]]:
        """Return (protected member ids, protected role ids)."""
        rows = await self.b.fetch(
            "SELECT target_id, target_type FROM exclusions WHERE guild_id=?", (guild_id,))
        members = {r["target_id"] for r in rows if r["target_type"] == MEMBER}
        roles = {r["target_id"] for r in rows if r["target_type"] == ROLE}
        return members, roles

    # ---- moderation log -----------------------------------------------
    async def log_action(self, guild_id: int, moderator_id: int, action: str,
                         target_count: int, success: int, failed: int) -> None:
        await self.b.execute(
            "INSERT INTO moderation_logs(guild_id, moderator_id, action, target_count, success_count, "
            "failure_count) VALUES (?,?,?,?,?,?)",
            (guild_id, moderator_id, action, target_count, success, failed))
