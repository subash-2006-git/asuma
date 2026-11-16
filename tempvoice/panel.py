"""The control panel: embed + buttons. This is the only way members control their rooms."""
from __future__ import annotations

import asyncio
import logging

import discord

from .manager import TempVoiceManager, run_action

log = logging.getLogger("tempvoice.panel")

DEFAULT_TITLE = "🎙️ TempVoice Control Panel"
DEFAULT_DESCRIPTION = ("Join your temporary channel, then use the buttons below.\n"
                       "Only the channel owner can change settings.")
MAX_TITLE, MAX_DESCRIPTION = 256, 2000


def tv(interaction: discord.Interaction) -> TempVoiceManager:
    return interaction.client.tv


def build_embed(settings: dict | None = None) -> discord.Embed:
    settings = settings or {}
    return discord.Embed(
        title=(settings.get("title") or DEFAULT_TITLE)[:MAX_TITLE],
        description=(settings.get("description") or DEFAULT_DESCRIPTION)[:MAX_DESCRIPTION],
        colour=discord.Colour.blurple())


async def load_embed(db, guild_id: int) -> discord.Embed:
    return build_embed(await db.get_panel(guild_id))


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


class BitrateModal(discord.ui.Modal, title="Set bitrate"):
    kbps = discord.ui.TextInput(label="Bitrate in kbps (8 - 384)", max_length=3)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.kbps.value.isdigit():
            await interaction.response.send_message("❌ Enter a number, for example 64.", ephemeral=True)
            return
        await run_action(interaction, tv(interaction).set_bitrate(interaction.user, int(self.kbps.value)))


class EditTextModal(discord.ui.Modal, title="Edit panel text"):
    def __init__(self, current: dict | None, message: discord.Message | None):
        super().__init__()
        current = current or {}
        self.message = message
        self.title_input = discord.ui.TextInput(
            label="Title", max_length=MAX_TITLE, default=current.get("title") or DEFAULT_TITLE)
        self.description_input = discord.ui.TextInput(
            label="Description", style=discord.TextStyle.paragraph, max_length=MAX_DESCRIPTION,
            default=current.get("description") or DEFAULT_DESCRIPTION)
        self.add_item(self.title_input)
        self.add_item(self.description_input)

    async def on_submit(self, interaction: discord.Interaction):
        title, description = self.title_input.value.strip(), self.description_input.value.strip()
        if not title or not description:
            await interaction.response.send_message("❌ Title and description can't be empty.", ephemeral=True)
            return
        await interaction.client.db.upsert_panel(interaction.guild.id, title=title, description=description)
        note = "✅ Panel text saved. New panels and rooms will use it."
        if self.message is not None:
            try:
                await self.message.edit(embed=build_embed({"title": title, "description": description}))
                note = "✅ Panel text saved and this panel updated. New panels and rooms will use it."
            except discord.HTTPException:
                log.warning("could not edit panel message %s", self.message.id)
        await interaction.response.send_message(note, ephemeral=True)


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
    """Persistent panel: custom_ids are stable so it survives bot restarts.

    `show_edit=False` (used for the panel inside each room) hides the admin-only Edit Text button.
    The bot registers the full view once, which keeps every panel message working.
    """

    def __init__(self, show_edit: bool = True):
        super().__init__(timeout=None)
        if not show_edit:
            self.remove_item(self.edit_text)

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

    @discord.ui.button(label="Bitrate", emoji="🎚️", custom_id="tv:bitrate", row=1)
    async def bitrate(self, i, b): await i.response.send_modal(BitrateModal())

    @discord.ui.button(label="Permit", emoji="✅", custom_id="tv:permit", row=1)
    async def permit(self, i, b):
        await i.response.send_message("Who should be permitted?", view=PickUserView("permit"), ephemeral=True)

    @discord.ui.button(label="Reject", emoji="⛔", custom_id="tv:reject", row=1)
    async def reject(self, i, b):
        await i.response.send_message("Who should be rejected?", view=PickUserView("reject"), ephemeral=True)

    @discord.ui.button(label="Transfer", emoji="🔁", custom_id="tv:transfer", row=2)
    async def transfer(self, i, b):
        await i.response.send_message("Transfer ownership to:", view=PickUserView("transfer"), ephemeral=True)

    @discord.ui.button(label="Reset Saved", emoji="🧹", custom_id="tv:reset", row=2)
    async def reset(self, i, b): await self._simple(i, "reset_prefs")

    @discord.ui.button(label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger,
                       custom_id="tv:delete", row=2)
    async def delete(self, i, b): await self._simple(i, "delete")

    @discord.ui.button(label="Edit Text", emoji="📝", style=discord.ButtonStyle.secondary,
                       custom_id="tv:edit_text", row=3)
    async def edit_text(self, i: discord.Interaction, b):
        if not i.user.guild_permissions.manage_guild:
            await i.response.send_message("❌ Only server admins (Manage Server) can edit the panel text.",
                                          ephemeral=True)
            return
        try:  # Discord only allows 3s to respond; fall back to the defaults if the DB is slow
            current = await asyncio.wait_for(i.client.db.get_panel(i.guild.id), timeout=2)
        except Exception:
            current = None
        await i.response.send_modal(EditTextModal(current, i.message))
