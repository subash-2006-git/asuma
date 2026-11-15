import asyncio
import types
from unittest.mock import AsyncMock, MagicMock

import discord

from tempvoice.cog import TempVoiceCog
from tempvoice.db import Database
from tempvoice.manager import TempVoiceManager
from tempvoice.panel import (DEFAULT_DESCRIPTION, DEFAULT_TITLE, ControlPanel, EditTextModal,
                             build_embed, load_embed)


def test_only_setup_slash_command_remains():
    cog = TempVoiceCog(MagicMock())
    assert [c.name for c in cog.app_command.commands] == ["setup"]


def test_embed_defaults_and_custom_text():
    e = build_embed(None)
    assert (e.title, e.description) == (DEFAULT_TITLE, DEFAULT_DESCRIPTION)
    e = build_embed({"title": "My Rooms", "description": "Click below"})
    assert (e.title, e.description) == ("My Rooms", "Click below")
    assert build_embed({"title": None, "description": ""}).title == DEFAULT_TITLE  # empty falls back


def test_panel_text_persists_per_guild(tmp_path):
    async def go():
        db = Database(str(tmp_path / "p.db")); await db.connect()
        assert (await load_embed(db, 1)).title == DEFAULT_TITLE
        await db.upsert_panel(1, title="Hello", description="World")
        await db.upsert_panel(1, panel_channel_id=555)          # partial update keeps the text
        assert (await load_embed(db, 1)).title == "Hello"
        assert (await db.get_panel(1))["panel_channel_id"] == 555
        assert (await load_embed(db, 2)).title == DEFAULT_TITLE  # other guilds unaffected
        await db.close()
    asyncio.run(go())


def test_room_panel_hides_edit_button_but_channel_panel_has_it():
    async def go():
        ids = lambda v: {c.custom_id for c in v.children}
        full, room = ControlPanel(show_edit=True), ControlPanel(show_edit=False)
        assert "tv:edit_text" in ids(full) and "tv:edit_text" not in ids(room)
        assert ids(room) <= ids(full)
        assert {"tv:lock", "tv:rename", "tv:bitrate", "tv:reset", "tv:delete", "tv:claim"} <= ids(room)
        assert len(full.children) <= 25
    asyncio.run(go())


def test_edit_text_denied_for_non_admin_and_saves_for_admin(tmp_path):
    async def go():
        db = Database(str(tmp_path / "e.db")); await db.connect()
        view = ControlPanel(show_edit=True)
        button = next(c for c in view.children if c.custom_id == "tv:edit_text")

        def interaction(manage):
            i = MagicMock()
            i.user.guild_permissions.manage_guild = manage
            i.guild.id = 7
            i.client.db = db
            i.response.send_message = AsyncMock()
            i.response.send_modal = AsyncMock()
            i.message = MagicMock(); i.message.edit = AsyncMock()
            return i

        member = interaction(False)
        await button.callback(member)
        member.response.send_modal.assert_not_awaited()
        assert "Manage Server" in member.response.send_message.await_args.args[0]

        admin = interaction(True)
        await button.callback(admin)
        modal = admin.response.send_modal.await_args.args[0]
        assert isinstance(modal, EditTextModal)
        modal.title_input._value, modal.description_input._value = "New title", "New description"
        await modal.on_submit(admin)
        assert (await db.get_panel(7))["title"] == "New title"
        edited = admin.message.edit.await_args.kwargs["embed"]
        assert (edited.title, edited.description) == ("New title", "New description")
        await db.close()
    asyncio.run(go())


def test_room_creation_posts_panel_in_room_chat(tmp_path):
    async def go():
        db = Database(str(tmp_path / "r.db")); await db.connect()
        await db.upsert_panel(1, title="Custom", description="Text")
        mgr = TempVoiceManager(MagicMock(), db, max_channels=5, create_cooldown=0)
        channel = MagicMock(); channel.guild.id = 1; channel.send = AsyncMock()
        await mgr._post_room_panel(channel)
        kwargs = channel.send.await_args.kwargs
        assert kwargs["embed"].title == "Custom"
        assert "tv:edit_text" not in {c.custom_id for c in kwargs["view"].children}
        # a failing send (no permission) must not raise
        channel.send = AsyncMock(side_effect=discord.Forbidden(types.SimpleNamespace(status=403, reason="x"), "no"))
        await mgr._post_room_panel(channel)
        await db.close()
    asyncio.run(go())
