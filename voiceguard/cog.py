"""Message listener: parse -> authorize -> handle -> reply."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from .handlers import COMMANDS, Ctx
from .parser import parse
from .permissions import NONE, PermissionService
from .repo import Repository
from .resolver import UsageError
from .service import VoiceService

log = logging.getLogger("voiceguard.cog")


class VoiceGuardCog(commands.Cog):
    def __init__(self, bot: commands.Bot, db, prefixes: list[str]):
        self.bot = bot
        self.prefixes = prefixes
        self.repo = Repository(db)
        self.voice = VoiceService()
        self.perms = PermissionService(bot, self.repo)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None or self.bot.user is None:
            return
        parsed = parse(message.content, self.prefixes, self.bot.user.id)
        if parsed is None:
            return
        command = COMMANDS.get(parsed.key)
        if command is None:
            return
        author = message.author
        if not isinstance(author, discord.Member):
            return

        try:
            level = await self.perms.level(author)
        except Exception:
            log.exception("permission check failed")
            return
        if level < command.level:
            if level == NONE:
                return  # unauthorized users get no response at all
            await self._reply(message, "❌ Only the server owner or the bot owner can do that.")
            return  # an admin using an owner-only command is told why

        ctx = Ctx(guild=message.guild, author=author, args=parsed.args, prefix=parsed.prefix,
                  repo=self.repo, voice=self.voice, level=level)
        try:
            reply = await command.handler(ctx)
        except UsageError as e:
            shown = "@bot " if parsed.prefix == "@mention" else parsed.prefix
            reply = f"❌ {e}\nUsage: `{shown}{command.usage}`"
        except discord.Forbidden:
            reply = "❌ I'm missing a permission for that (Mute / Deafen / Move Members)."
        except discord.HTTPException as e:
            log.warning("discord API error: %s", e)
            reply = "❌ Discord rejected the request. Please try again shortly."
        except Exception:
            log.exception("command failed: %s", parsed.key)
            reply = "❌ Something went wrong (a database or API error). Please try again."

        await self._reply(message, reply)

    @staticmethod
    async def _reply(message: discord.Message, text: str) -> None:
        try:
            await message.reply(text, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("could not reply in channel %s", message.channel.id)
