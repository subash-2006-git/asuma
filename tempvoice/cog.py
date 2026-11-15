"""Gateway listeners and the one admin command (/tempvoice setup). Members use the panel only."""
from __future__ import annotations

import logging
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from .manager import TempVoiceManager
from .panel import ControlPanel, load_embed

log = logging.getLogger("tempvoice.cog")

PANEL_CHANNEL_NAME = "tempvoice-panel"


@app_commands.guild_only()
class TempVoiceCog(commands.GroupCog, group_name="tempvoice", group_description="Temporary voice channels"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ready_done = False

    @property
    def tv(self) -> TempVoiceManager:
        return self.bot.tv

    # ---- listeners ----
    @commands.Cog.listener()
    async def on_ready(self):
        if not self._ready_done:
            self._ready_done = True
            await self.tv.reconcile()

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        await self.tv.on_voice_state_update(member, before, after)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self.tv.on_channel_delete(channel)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await self.tv.on_guild_remove(guild)

    # ---- admin setup (the only slash command) ----
    @app_commands.command(name="setup", description="Configure Join-to-Create and post the control panel")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        trigger="Existing 'Join to Create' voice channel (created for you if omitted)",
        category="Category for new temporary channels",
        panel_channel="Text channel for the control panel (created if omitted)",
        cleanup_delay="Seconds to wait before deleting an empty channel",
        default_limit="Default user limit (0 = unlimited)",
        ownership_mode="When the owner leaves: auto-transfer, or let others claim from the panel",
        enabled="Enable or disable the system")
    async def setup(self, interaction: discord.Interaction,
                    trigger: Optional[discord.VoiceChannel] = None,
                    category: Optional[discord.CategoryChannel] = None,
                    panel_channel: Optional[discord.TextChannel] = None,
                    cleanup_delay: app_commands.Range[int, 0, 3600] = 10,
                    default_limit: app_commands.Range[int, 0, 99] = 0,
                    ownership_mode: Literal["transfer", "claim"] = "transfer",
                    enabled: bool = True):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("❌ You need Manage Server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        guild, db = interaction.guild, self.tv.db

        if trigger is None:
            trigger = await guild.create_voice_channel(
                "➕ Join to Create", category=category, reason="TempVoice setup")
        await db.upsert_config(
            guild.id, trigger_channel_id=trigger.id,
            category_id=category.id if category else None, default_user_limit=default_limit,
            cleanup_delay=cleanup_delay, enabled=int(enabled), ownership_mode=ownership_mode)

        panel_note = ""
        try:
            if panel_channel is None:
                saved = await db.get_panel(guild.id)
                saved_id = saved["panel_channel_id"] if saved else None
                panel_channel = guild.get_channel(saved_id) if saved_id else None
                if not isinstance(panel_channel, discord.TextChannel):
                    panel_channel = await guild.create_text_channel(
                        PANEL_CHANNEL_NAME, category=category, reason="TempVoice setup",
                        topic="Join a temp voice room, then use the buttons.")
            await panel_channel.send(embed=await load_embed(db, guild.id), view=ControlPanel(show_edit=True))
            await db.upsert_panel(guild.id, panel_channel_id=panel_channel.id)
            panel_note = f" Panel posted in {panel_channel.mention}."
        except discord.Forbidden:
            panel_note = (" ⚠️ I couldn't post the panel: I need Send Messages and Embed Links "
                          "in that channel.")

        await interaction.followup.send(
            f"✅ Configured. Join {trigger.mention} to create a room.{panel_note} "
            f"Cleanup delay: {cleanup_delay}s, owner-leaves mode: {ownership_mode}. "
            "Admins can change the panel text with the **Edit Text** button.", ephemeral=True)
