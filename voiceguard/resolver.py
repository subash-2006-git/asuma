"""Target resolution: turn command arguments into Discord members, roles and voice channels."""
from __future__ import annotations

import re

import discord

_MEMBER = re.compile(r"^<@!?(\d{15,22})>$")
_ROLE = re.compile(r"^<@&(\d{15,22})>$")
_CHANNEL = re.compile(r"^<#(\d{15,22})>$")
_ID = re.compile(r"^\d{15,22}$")


class UsageError(Exception):
    """Bad or missing command arguments. The message is shown to the (authorized) user."""


def _extract_id(token: str, mention_re: re.Pattern) -> int | None:
    m = mention_re.match(token)
    if m:
        return int(m.group(1))
    return int(token) if _ID.match(token) else None


async def resolve_member(guild: discord.Guild, token: str) -> discord.Member:
    uid = _extract_id(token, _MEMBER)
    if uid is None:
        raise UsageError(f"`{token}` is not a member mention or ID.")
    member = guild.get_member(uid)
    if member is None:
        try:
            member = await guild.fetch_member(uid)
        except discord.HTTPException:
            raise UsageError("That member isn't in this server.")
    return member


def resolve_role(guild: discord.Guild, token: str) -> discord.Role:
    rid = _extract_id(token, _ROLE)
    role = guild.get_role(rid) if rid else None
    if role is None:
        raise UsageError(f"`{token}` is not a role in this server (use a role mention or ID).")
    return role


def resolve_voice_channel(guild: discord.Guild, token: str):
    cid = _extract_id(token, _CHANNEL)
    channel = guild.get_channel(cid) if cid else None
    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        raise UsageError(f"`{token}` is not a voice channel in this server (use a channel mention or ID).")
    return channel


def members_in_voice(guild: discord.Guild) -> list[discord.Member]:
    out = []
    for channel in [*guild.voice_channels, *guild.stage_channels]:
        out.extend(channel.members)
    return out


async def resolve_targets(guild: discord.Guild, author: discord.Member, args: list[str]):
    """Resolve [] / ['all'] / ['@member'] / ['role', '@Role'] into (members, description)."""
    if not args or args[0].lower() == "all":
        if author.voice is None or author.voice.channel is None:
            raise UsageError("Join a voice channel first, or name a member / `role @Role`.")
        channel = author.voice.channel
        return list(channel.members), f"everyone in {channel.name}"
    if args[0].lower() == "role":
        if len(args) < 2:
            raise UsageError("Missing role. Use `role @Role`.")
        role = resolve_role(guild, args[1])
        return [m for m in members_in_voice(guild) if role in m.roles], f"members with {role.name}"
    member = await resolve_member(guild, args[0])
    if member.voice is None or member.voice.channel is None:
        raise UsageError(f"{member.display_name} isn't in a voice channel.")
    return [member], member.display_name
