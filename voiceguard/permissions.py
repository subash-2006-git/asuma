"""Access control: super admin (server owner / bot owner or team) and custom admins."""
from __future__ import annotations

import logging

NONE, ADMIN, SUPER = 0, 1, 2
log = logging.getLogger("voiceguard.permissions")


class PermissionService:
    def __init__(self, bot, repo):
        self.bot = bot
        self.repo = repo
        self._owner_ids: set[int] | None = None

    async def _bot_owner_ids(self) -> set[int]:
        if self._owner_ids is None:
            try:
                app = await self.bot.application_info()
                ids = {app.owner.id}
                if app.team:
                    ids.add(app.team.owner_id)
                    ids.update(m.id for m in app.team.members)
                self._owner_ids = ids
            except Exception:
                log.exception("could not load application owner info")
                return set()  # not cached, so we retry on the next command
        return self._owner_ids

    async def level(self, member) -> int:
        if member.id == member.guild.owner_id or member.id in await self._bot_owner_ids():
            return SUPER
        if await self.repo.is_admin(member.guild.id, member.id):
            return ADMIN
        return NONE
