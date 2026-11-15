"""One handler per command, plus the command table (required level, usage, summary)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

import discord

from .permissions import ADMIN, SUPER
from .repo import MEMBER, ROLE
from .resolver import (UsageError, resolve_member, resolve_role, resolve_targets,
                       resolve_voice_channel)

log = logging.getLogger("voiceguard.handlers")


@dataclass
class Ctx:
    guild: discord.Guild
    author: discord.Member
    args: list[str]
    prefix: str
    repo: object
    voice: object
    level: int


@dataclass(frozen=True)
class Command:
    handler: Callable[[Ctx], Awaitable[str]]
    level: int
    usage: str
    summary: str


# ---------------------------------------------------------------- moderation
async def _run_action(ctx: Ctx, action: str, members, channel=None) -> str:
    if not members:
        raise UsageError("No members to target.")
    skip_members, skip_roles = await ctx.repo.get_exclusions(ctx.guild.id)
    report = await ctx.voice.run(
        action, members, ctx.author.id, skip_members, skip_roles, channel=channel,
        reason=f"VoiceGuard: {action} by {ctx.author}")
    try:
        await ctx.repo.log_action(ctx.guild.id, ctx.author.id, report.action,
                                  report.total, report.success, report.failed)
    except Exception:
        log.exception("could not write moderation log")  # never hide the report because of this
    return report.format()


def _moderation(action: str):
    async def handler(ctx: Ctx) -> str:
        members, _ = await resolve_targets(ctx.guild, ctx.author, ctx.args)
        return await _run_action(ctx, action, members)
    return handler


async def move_all(ctx: Ctx) -> str:
    if len(ctx.args) != 1:
        raise UsageError("Missing destination channel.")
    channel = resolve_voice_channel(ctx.guild, ctx.args[0])
    members, _ = await resolve_targets(ctx.guild, ctx.author, [])
    return await _run_action(ctx, "move", members, channel)


async def move_member(ctx: Ctx) -> str:
    if len(ctx.args) != 2:
        raise UsageError("Provide a member and a destination channel.")
    channel = resolve_voice_channel(ctx.guild, ctx.args[1])
    members, _ = await resolve_targets(ctx.guild, ctx.author, [ctx.args[0]])
    return await _run_action(ctx, "move", members, channel)


async def move_role(ctx: Ctx) -> str:
    if len(ctx.args) != 2:
        raise UsageError("Provide a role and a destination channel.")
    channel = resolve_voice_channel(ctx.guild, ctx.args[1])
    members, _ = await resolve_targets(ctx.guild, ctx.author, ["role", ctx.args[0]])
    return await _run_action(ctx, "move", members, channel)


# ---------------------------------------------------------------- exclusions
async def _exclusion_target(ctx: Ctx) -> tuple[int, str, str]:
    if not ctx.args:
        raise UsageError("Name a member or use `role @Role`.")
    if ctx.args[0].lower() == "role":
        if len(ctx.args) < 2:
            raise UsageError("Missing role. Use `role @Role`.")
        role = resolve_role(ctx.guild, ctx.args[1])
        return role.id, ROLE, f"Role **{discord.utils.escape_markdown(role.name)}**"
    member = await resolve_member(ctx.guild, ctx.args[0])
    return member.id, MEMBER, f"**{discord.utils.escape_markdown(member.display_name)}**"


async def skip(ctx: Ctx) -> str:
    target_id, kind, label = await _exclusion_target(ctx)
    if await ctx.repo.add_exclusion(ctx.guild.id, target_id, kind, ctx.author.id):
        return f"✅ {label} is now protected from moderation actions."
    return f"{label} is already protected."


async def unskip(ctx: Ctx) -> str:
    target_id, kind, label = await _exclusion_target(ctx)
    if await ctx.repo.remove_exclusion(ctx.guild.id, target_id, kind):
        return f"✅ {label} is no longer protected."
    return f"{label} wasn't protected."


async def skip_list(ctx: Ctx) -> str:
    members, roles = await ctx.repo.get_exclusions(ctx.guild.id)
    if not members and not roles:
        return "No protected members or roles."
    lines = ["**Protected from moderation**"]
    if members:
        lines.append("Members: " + ", ".join(f"<@{i}>" for i in sorted(members)))
    if roles:
        lines.append("Roles: " + ", ".join(f"<@&{i}>" for i in sorted(roles)))
    return "\n".join(lines)


# ---------------------------------------------------------------- administrators
async def add_admin(ctx: Ctx) -> str:
    if len(ctx.args) != 1:
        raise UsageError("Name the member to promote.")
    member = await resolve_member(ctx.guild, ctx.args[0])
    if member.bot:
        raise UsageError("Bots can't be administrators.")
    if member.id == ctx.guild.owner_id:
        return "The server owner already has full access."
    if await ctx.repo.add_admin(ctx.guild.id, member.id, ctx.author.id):
        return f"✅ {member.mention} is now a VoiceGuard admin."
    return f"{member.mention} is already an admin."


async def remove_admin(ctx: Ctx) -> str:
    if len(ctx.args) != 1:
        raise UsageError("Name the admin to remove.")
    member = await resolve_member(ctx.guild, ctx.args[0])
    if await ctx.repo.remove_admin(ctx.guild.id, member.id):
        return f"✅ {member.mention} is no longer an admin."
    return f"{member.mention} isn't an admin."


async def admins(ctx: Ctx) -> str:
    ids = await ctx.repo.list_admins(ctx.guild.id)
    owner = f"<@{ctx.guild.owner_id}>"
    return "**Admins**\nOwner: " + owner + "\nCustom: " + (", ".join(f"<@{i}>" for i in ids) or "none")


# ---------------------------------------------------------------- help / incomplete commands
def _group_usage(title: str, lines: list[str]):
    async def handler(ctx: Ctx) -> str:
        p = "@bot " if ctx.prefix == "@mention" else ctx.prefix
        raise UsageError(title + "\n" + "\n".join(f"`{p}{line}`" for line in lines))
    return handler


async def help_command(ctx: Ctx) -> str:
    p = "@bot " if ctx.prefix == "@mention" else ctx.prefix
    lines = ["**VoiceGuard commands**", "Target = nothing / `all` (your channel), `@member`, or `role @Role`.", ""]
    for cmd in COMMANDS.values():
        if cmd.level <= ctx.level and cmd.summary:
            lines.append(f"`{p}{cmd.usage}` - {cmd.summary}")
    return "\n".join(lines)


COMMANDS: dict[str, Command] = {
    "disconnect": Command(_moderation("disconnect"), ADMIN, "disconnect [all|@m|role @R]", "disconnect from voice"),
    "server_mute": Command(_moderation("mute"), ADMIN, "server mute [@m|role @R]", "server mute"),
    "server_unmute": Command(_moderation("unmute"), ADMIN, "server unmute [@m|role @R]", "remove server mute (ignores skips)"),
    "server_deafen": Command(_moderation("deafen"), ADMIN, "server deafen [@m|role @R]", "server deafen"),
    "server_undeafen": Command(_moderation("undeafen"), ADMIN, "server undeafen [@m|role @R]", "remove server deafen (ignores skips)"),
    "move_all": Command(move_all, ADMIN, "move all <channel>", "move everyone in your channel"),
    "move_member": Command(move_member, ADMIN, "move member @m <channel>", "move one member"),
    "move_role": Command(move_role, ADMIN, "move role @R <channel>", "move everyone with a role"),
    "skip": Command(skip, ADMIN, "skip @m | skip role @R", "protect a member or role"),
    "unskip": Command(unskip, ADMIN, "unskip @m | unskip role @R", "remove protection"),
    "skip_list": Command(skip_list, ADMIN, "skip list", "show protected members and roles"),
    "add_admin": Command(add_admin, SUPER, "add admin @m", "make someone an admin (owner only)"),
    "remove_admin": Command(remove_admin, SUPER, "remove admin @m", "remove an admin (owner only)"),
    "admins": Command(admins, ADMIN, "admins", "list admins"),
    "help": Command(help_command, ADMIN, "help", "this message"),
    # Group words typed without a sub-command: reply with usage (summary is empty so help skips them).
    "server": Command(_group_usage("Incomplete command.", [
        "server mute", "server unmute", "server deafen", "server undeafen"]), ADMIN, "server <mute|unmute|deafen|undeafen>", ""),
    "move": Command(_group_usage("Incomplete command.", [
        "move all <channel>", "move member @m <channel>", "move role @R <channel>"]), ADMIN, "move <all|member|role>", ""),
    "add": Command(_group_usage("Incomplete command.", ["add admin @m"]), ADMIN, "add admin @m", ""),
    "remove": Command(_group_usage("Incomplete command.", ["remove admin @m"]), ADMIN, "remove admin @m", ""),
}
