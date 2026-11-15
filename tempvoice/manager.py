"""Voice Manager + Permission Manager + Cleanup Manager (HLD sections 3, 4, 9)."""
from __future__ import annotations

import asyncio
import logging
import re
import time

import discord

from .db import Database

log = logging.getLogger("tempvoice.manager")

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class UserError(Exception):
    """An error whose message is safe to show to the end user."""


def sanitize_name(raw: str, fallback: str = "Voice Room") -> str:
    name = _CONTROL_CHARS.sub("", raw).strip()[:100]
    return name or fallback


class TempVoiceManager:
    def __init__(self, bot: discord.Client, db: Database, *, max_channels: int, create_cooldown: float):
        self.bot = bot
        self.db = db
        self.max_channels = max_channels
        self.create_cooldown = create_cooldown
        self._cleanup: dict[int, asyncio.Task] = {}
        self._create_locks: dict[int, asyncio.Lock] = {}
        self._last_create: dict[int, float] = {}

    # ------------------------------------------------------------------
    # Gateway event entry points
    # ------------------------------------------------------------------
    async def on_voice_state_update(self, member: discord.Member,
                                    before: discord.VoiceState, after: discord.VoiceState) -> None:
        if before.channel == after.channel:
            return
        try:
            if before.channel is not None:
                await self._on_leave(member, before.channel)
            if after.channel is not None:
                await self._on_join(member, after.channel)
        except Exception:
            log.exception("voice_state_update failed guild=%s member=%s", member.guild.id, member.id)

    async def on_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        self._cancel_cleanup(channel.id)
        await self.db.delete_channel(channel.id)
        cfg = await self.db.get_config(channel.guild.id)
        if cfg and cfg["trigger_channel_id"] == channel.id:
            await self.db.upsert_config(channel.guild.id, trigger_channel_id=None)
            log.warning("trigger channel deleted guild=%s; run /tempvoice setup again", channel.guild.id)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        for rec in [r for r in await self.db.list_channels() if r["guild_id"] == guild.id]:
            self._cancel_cleanup(rec["channel_id"])
        await self.db.delete_guild(guild.id)

    # ------------------------------------------------------------------
    # Restart recovery
    # ------------------------------------------------------------------
    async def reconcile(self) -> None:
        """Re-sync DB with Discord after a restart."""
        for rec in await self.db.list_channels():
            guild = self.bot.get_guild(rec["guild_id"])
            if guild is None:
                continue  # guild unavailable; keep record
            channel = guild.get_channel(rec["channel_id"])
            if channel is None:
                await self.db.delete_channel(rec["channel_id"])
            elif not channel.members:
                cfg = await self.db.get_config(guild.id)
                self._schedule_cleanup(channel, (cfg or {}).get("cleanup_delay", 10))
            elif not any(m.id == rec["owner_id"] for m in channel.members):
                await self._handle_owner_left(channel, rec)
        log.info("reconcile complete")

    # ------------------------------------------------------------------
    # Join / leave handling
    # ------------------------------------------------------------------
    async def _on_join(self, member: discord.Member, channel: discord.VoiceChannel) -> None:
        cfg = await self.db.get_config(member.guild.id)
        if cfg and cfg["enabled"] and cfg["trigger_channel_id"] == channel.id:
            await self._create_for(member, channel, cfg)
        elif await self.db.get_channel(channel.id):
            self._cancel_cleanup(channel.id)

    async def _on_leave(self, member: discord.Member, channel: discord.VoiceChannel) -> None:
        rec = await self.db.get_channel(channel.id)
        if not rec:
            return
        cfg = await self.db.get_config(member.guild.id) or {}
        if not channel.members:
            self._schedule_cleanup(channel, cfg.get("cleanup_delay", 10))
        elif member.id == rec["owner_id"]:
            await self._handle_owner_left(channel, rec, cfg)

    async def _handle_owner_left(self, channel, rec, cfg=None) -> None:
        cfg = cfg or await self.db.get_config(channel.guild.id) or {}
        if cfg.get("ownership_mode", "transfer") != "transfer":
            return  # 'claim' mode: someone must run /tempvoice claim
        candidates = [m for m in channel.members if not m.bot]
        if candidates:
            await self._set_owner(channel, rec, candidates[0])

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------
    async def _create_for(self, member: discord.Member, trigger: discord.VoiceChannel, cfg: dict) -> None:
        if member.bot:
            return
        lock = self._create_locks.setdefault(member.id, asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            now = time.monotonic()
            if now - self._last_create.get(member.id, 0.0) < self.create_cooldown:
                await self._safe_disconnect(member)
                return
            if await self.db.count_channels(member.guild.id) >= self.max_channels:
                log.warning("channel cap reached guild=%s", member.guild.id)
                await self._safe_disconnect(member)
                return
            self._last_create[member.id] = now

            guild = member.guild
            category = guild.get_channel(cfg["category_id"]) if cfg["category_id"] else trigger.category
            pref = await self.db.get_pref(guild.id, member.id) or {}
            name = sanitize_name(pref.get("channel_name") or f"{member.display_name}'s Room")
            limit = pref["user_limit"] if pref.get("user_limit") is not None else cfg["default_user_limit"]
            extra = {}
            if pref.get("bitrate") and pref["bitrate"] >= 8000:
                extra["bitrate"] = min(pref["bitrate"], guild.bitrate_limit)

            try:
                channel = await guild.create_voice_channel(
                    name, category=category, user_limit=limit, **extra,
                    reason=f"TempVoice: created for {member}")
            except discord.Forbidden:
                me = guild.me.guild_permissions
                missing = [p for p in ("view_channel", "manage_channels", "connect", "move_members")
                           if not getattr(me, p)]
                log.error("cannot create channel in guild=%s category=%s; bot is missing server-wide: %s "
                          "(also check category overrides and that the bot can see the category)",
                          guild.id, category.id if category else None, missing or "nothing (category override?)")
                self._last_create.pop(member.id, None)
                return
            await self.db.add_channel(channel.id, guild.id, member.id, name, limit)
            try:
                # The bot needs its own member-level override: locking/hiding denies @everyone, and
                # without this the bot would lose access to the channel it has to keep managing.
                await channel.set_permissions(guild.me, overwrite=discord.PermissionOverwrite(
                    view_channel=True, connect=True, manage_channels=True, move_members=True,
                    send_messages=True, embed_links=True, read_message_history=True))
                await channel.set_permissions(member, overwrite=discord.PermissionOverwrite(
                    view_channel=True, connect=True, move_members=True))
            except discord.Forbidden:
                log.error("created channel %s but cannot set owner permissions (bot lacks "
                          "View/Connect/Move Members in that category); owner will still be moved", channel.id)
            await self._restore_prefs(channel, member, pref)
            try:
                await member.move_to(channel, reason="TempVoice: move to new channel")
            except discord.HTTPException:
                # Member left before we could move them (or no Move Members perm).
                log.info("move failed, removing channel %s", channel.id)
                await self.delete_channel(channel.id)
                return
            await self._post_room_panel(channel)

    async def _post_room_panel(self, channel: discord.VoiceChannel) -> None:
        """Post the control panel in the room's own text chat (members control the room from here)."""
        from .panel import ControlPanel, load_embed  # local import: panel imports this module
        try:
            await channel.send(embed=await load_embed(self.db, channel.guild.id),
                               view=ControlPanel(show_edit=False))
        except discord.HTTPException:
            log.warning("could not post the panel in room %s (needs Send Messages / Embed Links)", channel.id)

    async def _restore_prefs(self, channel: discord.VoiceChannel, owner: discord.Member, pref: dict) -> None:
        """Re-apply the owner's saved lock/hide state and permit/reject lists to a new room."""
        guild = channel.guild
        locked, hidden = bool(pref.get("is_locked")), bool(pref.get("is_hidden"))
        try:
            if locked or hidden:
                await channel.set_permissions(guild.default_role, overwrite=discord.PermissionOverwrite(
                    connect=False if locked else None, view_channel=False if hidden else None))
                await self.db.update_channel(channel.id, is_locked=int(locked), is_hidden=int(hidden))
            for p in await self.db.get_user_perms(guild.id, owner.id):
                target = guild.get_member(p["member_id"])
                if target is None:
                    try:
                        target = await guild.fetch_member(p["member_id"])
                    except discord.HTTPException:
                        continue  # left the server
                allow = p["permission_type"] == "permit"
                await channel.set_permissions(target, overwrite=discord.PermissionOverwrite(
                    view_channel=allow, connect=allow))
                await self.db.set_permission(channel.id, target.id, p["permission_type"])
        except discord.HTTPException:
            log.exception("could not fully restore saved settings for %s in channel %s", owner.id, channel.id)

    @staticmethod
    async def _safe_disconnect(member: discord.Member) -> None:
        try:
            await member.move_to(None, reason="TempVoice: creation refused")
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------
    def _schedule_cleanup(self, channel: discord.VoiceChannel, delay: int) -> None:
        self._cancel_cleanup(channel.id)
        self._cleanup[channel.id] = asyncio.create_task(self._cleanup_after(channel.id, delay))

    def _cancel_cleanup(self, channel_id: int) -> None:
        task = self._cleanup.pop(channel_id, None)
        # Never cancel the task we're running in: the cleanup timer itself calls delete_channel(),
        # and cancelling itself would abort the Discord delete request.
        if task and task is not asyncio.current_task():
            task.cancel()

    async def _cleanup_after(self, channel_id: int, delay: int) -> None:
        me = asyncio.current_task()
        try:
            await asyncio.sleep(delay)
            channel = self.bot.get_channel(channel_id)
            if channel is not None and channel.members:
                return
            await self.delete_channel(channel_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("cleanup failed channel=%s", channel_id)
        finally:
            if self._cleanup.get(channel_id) is me:
                del self._cleanup[channel_id]

    async def delete_channel(self, channel_id: int) -> None:
        """Delete a *temporary* channel. Permanent channels are never touched."""
        if not await self.db.get_channel(channel_id):
            return
        self._cancel_cleanup(channel_id)
        channel = self.bot.get_channel(channel_id)
        log.info("deleting temp channel %s (cached=%s)", channel_id, channel is not None)
        try:
            if channel is None:
                channel = await self.bot.fetch_channel(channel_id)
            await channel.delete(reason="TempVoice: channel removed")
        except discord.NotFound:
            pass  # already gone
        except Exception:
            # Keep the DB row so reconcile/cleanup can retry instead of orphaning the channel.
            log.exception("failed to delete temp channel %s", channel_id)
            return
        await self.db.delete_channel(channel_id)

    # ------------------------------------------------------------------
    # Ownership / permission resolution
    # ------------------------------------------------------------------
    async def _current(self, member: discord.Member) -> tuple[discord.VoiceChannel, dict]:
        vs = member.voice
        if not vs or not vs.channel:
            raise UserError("Join your temporary voice channel first.")
        rec = await self.db.get_channel(vs.channel.id)
        if not rec:
            raise UserError("This is not a temporary voice channel.")
        return vs.channel, rec

    async def _owned(self, member: discord.Member) -> tuple[discord.VoiceChannel, dict]:
        channel, rec = await self._current(member)
        if rec["owner_id"] != member.id:
            raise UserError("Only the channel owner can do that.")
        return channel, rec

    @staticmethod
    async def _set_ow(channel, target, **perms) -> None:
        ow = channel.overwrites_for(target)
        ow.update(**perms)
        # Always PUT the overwrite (even if empty). Deleting it needs Manage Roles, which the
        # bot isn't required to have (DELETE fails with 50001 Missing Access).
        await channel.set_permissions(target, overwrite=ow)

    async def _set_owner(self, channel, rec, new_owner: discord.Member) -> None:
        old = channel.guild.get_member(rec["owner_id"])
        if old is not None:
            await self._set_ow(channel, old, view_channel=None, connect=None, move_members=None)
        await self._set_ow(channel, new_owner, view_channel=True, connect=True, move_members=True)
        await self.db.clear_permission(channel.id, new_owner.id)
        await self.db.update_channel(channel.id, owner_id=new_owner.id)

    # ------------------------------------------------------------------
    # Owner actions (each returns a user-facing message)
    # ------------------------------------------------------------------
    async def rename(self, member, raw_name: str) -> str:
        channel, _ = await self._owned(member)
        name = sanitize_name(raw_name, "")
        if not name:
            raise UserError("Please provide a valid name.")
        try:
            await asyncio.wait_for(channel.edit(name=name, reason="TempVoice: rename"), timeout=15)
        except asyncio.TimeoutError:
            raise UserError("Discord limits renames to 2 per 10 minutes. Try again later.")
        await self.db.update_channel(channel.id, channel_name=name)
        await self.db.upsert_pref(channel.guild.id, member.id, channel_name=name)
        return f"Channel renamed to **{discord.utils.escape_markdown(name)}**."

    async def set_limit(self, member, limit: int) -> str:
        channel, _ = await self._owned(member)
        if not 0 <= limit <= 99:
            raise UserError("Limit must be between 0 (unlimited) and 99.")
        await channel.edit(user_limit=limit, reason="TempVoice: limit")
        await self.db.update_channel(channel.id, user_limit=limit)
        await self.db.upsert_pref(channel.guild.id, member.id, user_limit=limit)
        return f"User limit set to **{limit or 'unlimited'}**."

    async def set_bitrate(self, member, kbps: int) -> str:
        channel, _ = await self._owned(member)
        max_kbps = channel.guild.bitrate_limit // 1000
        if not 8 <= kbps <= max_kbps:
            raise UserError(f"Bitrate must be between 8 and {int(max_kbps)} kbps for this server.")
        await channel.edit(bitrate=kbps * 1000, reason="TempVoice: bitrate")
        await self.db.upsert_pref(channel.guild.id, member.id, bitrate=kbps * 1000)
        return f"Bitrate set to **{kbps} kbps**."

    async def set_locked(self, member, locked: bool) -> str:
        channel, _ = await self._owned(member)
        await self._set_ow(channel, channel.guild.default_role, connect=False if locked else None)
        await self.db.update_channel(channel.id, is_locked=int(locked))
        await self.db.upsert_pref(channel.guild.id, member.id, is_locked=int(locked))
        return "Channel locked 🔒" if locked else "Channel unlocked 🔓"

    async def set_hidden(self, member, hidden: bool) -> str:
        channel, _ = await self._owned(member)
        await self._set_ow(channel, channel.guild.default_role, view_channel=False if hidden else None)
        await self.db.update_channel(channel.id, is_hidden=int(hidden))
        await self.db.upsert_pref(channel.guild.id, member.id, is_hidden=int(hidden))
        return "Channel hidden 🙈" if hidden else "Channel visible 👁️"

    def _check_target(self, member, target, rec) -> None:
        if target.id == member.id or target.id == rec["owner_id"]:
            raise UserError("You can't target yourself or the owner.")
        if target.bot:
            raise UserError("You can't target bots.")

    async def permit(self, member, target: discord.Member) -> str:
        channel, rec = await self._owned(member)
        self._check_target(member, target, rec)
        await self._set_ow(channel, target, view_channel=True, connect=True)
        await self.db.set_permission(channel.id, target.id, "permit")
        await self.db.set_user_perm(channel.guild.id, member.id, target.id, "permit")
        return f"{target.mention} can now join this channel."

    async def reject(self, member, target: discord.Member) -> str:
        channel, rec = await self._owned(member)
        self._check_target(member, target, rec)
        await self._set_ow(channel, target, view_channel=False, connect=False)
        await self.db.set_permission(channel.id, target.id, "reject")
        await self.db.set_user_perm(channel.guild.id, member.id, target.id, "reject")
        if target.voice and target.voice.channel == channel:
            await self._safe_disconnect(target)
        return f"{target.mention} has been rejected from this channel."

    async def transfer(self, member, target: discord.Member) -> str:
        channel, rec = await self._owned(member)
        self._check_target(member, target, rec)
        if not target.voice or target.voice.channel != channel:
            raise UserError("The new owner must be in this channel.")
        await self._set_owner(channel, rec, target)
        return f"Ownership transferred to {target.mention}."

    async def claim(self, member) -> str:
        channel, rec = await self._current(member)
        if rec["owner_id"] == member.id:
            raise UserError("You already own this channel.")
        if any(m.id == rec["owner_id"] for m in channel.members):
            raise UserError("The owner is still in the channel.")
        await self._set_owner(channel, rec, member)
        return "You are now the owner of this channel."

    async def reset_prefs(self, member) -> str:
        await self.db.clear_prefs(member.guild.id, member.id)
        return "Your saved room settings were cleared. Your next room will use the defaults."

    async def delete(self, member) -> str:
        channel, _ = await self._owned(member)
        await self.delete_channel(channel.id)
        return "Channel deleted."


async def run_action(interaction: discord.Interaction, coro) -> None:
    """Defer, run an action coroutine, and report success/failure ephemerally."""
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True)
    try:
        msg = await coro
    except UserError as e:
        msg = f"❌ {e}"
    except discord.Forbidden as e:
        log.warning("forbidden: code=%s text=%s", getattr(e, "code", None), getattr(e, "text", None), exc_info=True)
        msg = "❌ I'm missing permissions for that (Manage Channels / Move Members)."
    except discord.NotFound:
        msg = "❌ That channel no longer exists."
    except discord.HTTPException as e:
        log.warning("discord API error: %s", e)
        msg = "❌ Discord rejected the request. Please try again shortly."
    except Exception:
        log.exception("unexpected error in action")
        msg = "❌ Something went wrong."
    await interaction.followup.send(msg, ephemeral=True)
