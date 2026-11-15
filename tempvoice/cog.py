"""Slash commands, control panel and gateway listeners."""
from __future__ import annotations

import logging
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from .manager import TempVoiceManager, run_action

log = logging.getLogger("tempvoice.cog")


def tv(interaction: discord.Interaction) -> TempVoiceManager:
    return interaction.client.tv


# ---------------------------------------------------------------- modals
class RenameModal(discord.ui.Modal, title="Rename channel"):
    name = discord.ui.TextInput(label="New name", max_length=100)

    async def on_submit(self, interaction: discord.Interaction):
        await run_action(interaction, tv(interaction).rename(interaction.user, self.name.value))


class LimitModal(discord.ui.Modal, title="Set user limit"):
    limit = discord.ui.TextInput(label="Limit (0 = unlimited, max 99)", max_length=2)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.limit.value.isdigit():
            await interaction.response.send_message("❌ Enter a number 0-99.", ephemeral=True)
            return
        await run_action(interaction, tv(interaction).set_limit(interaction.user, int(self.limit.value)))


class PickUserView(discord.ui.View):
    """Ephemeral user-select used by Permit / Reject / Transfer buttons."""

    def __init__(self, action: str):
        super().__init__(timeout=60)
        self.action = action

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Choose a member")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        target = select.values[0]
        if not isinstance(target, discord.Member):
            target = interaction.guild.get_member(target.id)
        if target is None:
            await interaction.response.send_message("❌ Member not found.", ephemeral=True)
            return
        await run_action(interaction, getattr(tv(interaction), self.action)(interaction.user, target))
        self.stop()


# ---------------------------------------------------------------- panel
class ControlPanel(discord.ui.View):
    """Persistent panel: custom_ids are stable so it survives bot restarts."""

    def __init__(self):
        super().__init__(timeout=None)

    async def _simple(self, interaction, method, *args):
        await run_action(interaction, getattr(tv(interaction), method)(interaction.user, *args))

    @discord.ui.button(label="Lock", emoji="🔒", custom_id="tv:lock", row=0)
    async def lock(self, i, b): await self._simple(i, "set_locked", True)

    @discord.ui.button(label="Unlock", emoji="🔓", custom_id="tv:unlock", row=0)
    async def unlock(self, i, b): await self._simple(i, "set_locked", False)

    @discord.ui.button(label="Hide", emoji="🙈", custom_id="tv:hide", row=0)
    async def hide(self, i, b): await self._simple(i, "set_hidden", True)

    @discord.ui.button(label="Unhide", emoji="👁️", custom_id="tv:unhide", row=0)
    async def unhide(self, i, b): await self._simple(i, "set_hidden", False)

    @discord.ui.button(label="Claim", emoji="👑", custom_id="tv:claim", row=0)
    async def claim(self, i, b): await self._simple(i, "claim")

    @discord.ui.button(label="Rename", emoji="✏️", custom_id="tv:rename", row=1)
    async def rename(self, i, b): await i.response.send_modal(RenameModal())

    @discord.ui.button(label="Limit", emoji="👥", custom_id="tv:limit", row=1)
    async def limit(self, i, b): await i.response.send_modal(LimitModal())

    @discord.ui.button(label="Permit", emoji="✅", custom_id="tv:permit", row=1)
    async def permit(self, i, b):
        await i.response.send_message("Who should be permitted?", view=PickUserView("permit"), ephemeral=True)

    @discord.ui.button(label="Reject", emoji="⛔", custom_id="tv:reject", row=1)
    async def reject(self, i, b):
        await i.response.send_message("Who should be rejected?", view=PickUserView("reject"), ephemeral=True)

    @discord.ui.button(label="Transfer", emoji="🔁", custom_id="tv:transfer", row=2)
    async def transfer(self, i, b):
        await i.response.send_message("Transfer ownership to:", view=PickUserView("transfer"), ephemeral=True)

    @discord.ui.button(label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger,
                       custom_id="tv:delete", row=2)
    async def delete(self, i, b): await self._simple(i, "delete")


def panel_embed() -> discord.Embed:
    return discord.Embed(
        title="🎙️ TempVoice Control Panel",
        description="Join your temporary channel, then use the buttons below.\n"
                    "Only the channel owner can change settings.",
        colour=discord.Colour.blurple())


# ---------------------------------------------------------------- cog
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

    # ---- admin ----
    @app_commands.command(name="setup", description="Configure the Join-to-Create system")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        trigger="Existing 'Join to Create' voice channel (created for you if omitted)",
        category="Category for new temporary channels",
        cleanup_delay="Seconds to wait before deleting an empty channel",
        default_limit="Default user limit (0 = unlimited)",
        ownership_mode="When the owner leaves: auto-transfer, or let others /claim",
        enabled="Enable or disable the system")
    async def setup(self, interaction: discord.Interaction,
                    trigger: Optional[discord.VoiceChannel] = None,
                    category: Optional[discord.CategoryChannel] = None,
                    cleanup_delay: app_commands.Range[int, 0, 3600] = 10,
                    default_limit: app_commands.Range[int, 0, 99] = 0,
                    ownership_mode: Literal["transfer", "claim"] = "transfer",
                    enabled: bool = True):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("❌ You need Manage Server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if trigger is None:
            trigger = await interaction.guild.create_voice_channel(
                "➕ Join to Create", category=category, reason="TempVoice setup")
        await self.tv.db.upsert_config(
            interaction.guild.id, trigger_channel_id=trigger.id,
            category_id=category.id if category else None, default_user_limit=default_limit,
            cleanup_delay=cleanup_delay, enabled=int(enabled), ownership_mode=ownership_mode)
        await interaction.followup.send(
            f"✅ Configured. Join {trigger.mention} to create a channel. "
            f"Cleanup delay: {cleanup_delay}s, mode: {ownership_mode}.", ephemeral=True)

    # ---- panel ----
    @app_commands.command(name="panel", description="Show the control panel")
    async def panel(self, interaction: discord.Interaction):
        public = interaction.user.guild_permissions.manage_guild
        await interaction.response.send_message(embed=panel_embed(), view=ControlPanel(), ephemeral=not public)

    # ---- owner commands ----
    @app_commands.command(name="rename", description="Rename your channel")
    async def rename(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 100]):
        await run_action(interaction, self.tv.rename(interaction.user, name))

    @app_commands.command(name="limit", description="Set the user limit (0 = unlimited)")
    async def limit(self, interaction: discord.Interaction, users: app_commands.Range[int, 0, 99]):
        await run_action(interaction, self.tv.set_limit(interaction.user, users))

    @app_commands.command(name="bitrate", description="Set the bitrate in kbps")
    async def bitrate(self, interaction: discord.Interaction, kbps: app_commands.Range[int, 8, 384]):
        await run_action(interaction, self.tv.set_bitrate(interaction.user, kbps))

    @app_commands.command(name="lock", description="Prevent others from joining")
    async def lock(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.set_locked(interaction.user, True))

    @app_commands.command(name="unlock", description="Allow others to join")
    async def unlock(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.set_locked(interaction.user, False))

    @app_commands.command(name="hide", description="Hide the channel from others")
    async def hide(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.set_hidden(interaction.user, True))

    @app_commands.command(name="unhide", description="Make the channel visible")
    async def unhide(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.set_hidden(interaction.user, False))

    @app_commands.command(name="permit", description="Allow a member to join")
    async def permit(self, interaction: discord.Interaction, member: discord.Member):
        await run_action(interaction, self.tv.permit(interaction.user, member))

    @app_commands.command(name="reject", description="Deny a member (disconnects them)")
    async def reject(self, interaction: discord.Interaction, member: discord.Member):
        await run_action(interaction, self.tv.reject(interaction.user, member))

    @app_commands.command(name="transfer", description="Transfer ownership to a member in the channel")
    async def transfer(self, interaction: discord.Interaction, member: discord.Member):
        await run_action(interaction, self.tv.transfer(interaction.user, member))

    @app_commands.command(name="claim", description="Claim a channel whose owner left")
    async def claim(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.claim(interaction.user))

    @app_commands.command(name="reset", description="Forget your saved room settings")
    async def reset(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.reset_prefs(interaction.user))

    @app_commands.command(name="delete", description="Delete your temporary channel")
    async def delete(self, interaction: discord.Interaction):
        await run_action(interaction, self.tv.delete(interaction.user))
