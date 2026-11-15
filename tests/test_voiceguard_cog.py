"""End-to-end through VoiceGuardCog.on_message with fake Discord objects and a real SQLite repo."""
import asyncio
import types
from unittest.mock import AsyncMock, MagicMock

import discord

from tempvoice.db import Database
from voiceguard.cog import VoiceGuardCog

def S(n):
    """Realistic 17-digit snowflake from a small number."""
    return 10**16 + n


BOT_ID, GUILD_ID, OWNER_ID = S(9000), S(1), S(100)
ALL_ROLES = {}


def make_member(uid, *, roles=(), channel=None, muted=False, bot=False):
    m = MagicMock(spec=discord.Member)
    m.id, m.bot, m.display_name, m.mention = uid, bot, f"user{uid}", f"<@{uid}>"
    m.roles = [ALL_ROLES.setdefault(r, types.SimpleNamespace(id=r, name=f"role{r}")) for r in roles]
    m.voice = types.SimpleNamespace(channel=channel, mute=muted, deaf=False) if channel else None
    m.edit = AsyncMock()
    m.move_to = AsyncMock()
    return m


def make_world():
    vc1 = MagicMock(spec=discord.VoiceChannel); vc1.id, vc1.name = S(10), "General"
    vc2 = MagicMock(spec=discord.VoiceChannel); vc2.id, vc2.name = S(20), "Other"
    owner = make_member(OWNER_ID, channel=vc1)
    admin = make_member(S(200), channel=vc1)
    pal = make_member(S(300), channel=vc1)
    vip = make_member(S(400), channel=vc1, roles=[S(77)])
    rando = make_member(S(500), channel=vc1)
    members = {m.id: m for m in (owner, admin, pal, vip, rando)}
    vc1.members = list(members.values())
    vc2.members = []
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.owner_id = GUILD_ID, OWNER_ID
    guild.get_member = lambda i: members.get(i)
    guild.fetch_member = AsyncMock(side_effect=discord.NotFound(types.SimpleNamespace(status=404, reason="x"), "nf"))
    guild.get_channel = lambda i: {S(10): vc1, S(20): vc2}.get(i)
    guild.get_role = lambda i: ALL_ROLES.get(i)
    guild.voice_channels, guild.stage_channels = [vc1, vc2], []
    for m in members.values():
        m.guild = guild
    ALL_ROLES[S(77)] = types.SimpleNamespace(id=S(77), name="VIP")
    return guild, members, vc1, vc2


class World:
    def __init__(self, tmp_path):
        self.guild, self.m, self.vc1, self.vc2 = make_world()
        self.loop = asyncio.new_event_loop()
        self.db = Database(str(tmp_path / "w.db")); self.loop.run_until_complete(self.db.connect())
        bot = MagicMock(); bot.user = types.SimpleNamespace(id=BOT_ID)
        bot.application_info = AsyncMock(return_value=types.SimpleNamespace(owner=types.SimpleNamespace(id=1), team=None))
        self.cog = VoiceGuardCog(bot, self.db, ["!", "."])
        self.cog.repo  # noqa

    def say(self, who, text):
        msg = MagicMock(spec=discord.Message)
        msg.author, msg.guild, msg.content = self.m[who], self.guild, text
        msg.channel = types.SimpleNamespace(id=1)
        msg.reply = AsyncMock()
        self.loop.run_until_complete(self.cog.on_message(msg))
        return msg.reply.await_args.args[0] if msg.reply.await_args else None

    def close(self):
        self.loop.run_until_complete(self.db.close()); self.loop.close()


def test_unauthorized_member_gets_no_reply_and_no_action(tmp_path):
    w = World(tmp_path)
    assert w.say(S(500), "!server mute") is None
    assert w.say(S(500), "!help") is None
    assert all(m.edit.await_count == 0 for m in w.m.values())
    w.close()


def test_owner_promotes_admin_who_can_moderate_but_not_promote(tmp_path):
    w = World(tmp_path)
    assert "now a VoiceGuard admin" in w.say(OWNER_ID, f"!add admin <@{S(200)}>")
    assert "already an admin" in w.say(OWNER_ID, f"!add admin <@{S(200)}>")           # no duplicates
    assert "Only the server owner" in w.say(S(200), f"!add admin <@{S(300)}>")          # admin is rejected
    assert "Only the server owner" in w.say(S(200), f"!remove admin <@{S(200)}>")
    assert "Successfully Muted" in w.say(S(200), "!server mute")                  # but can moderate
    w.close()


def test_skip_member_and_role_and_executor_are_protected(tmp_path):
    w = World(tmp_path)
    w.say(OWNER_ID, f"!add admin <@{S(200)}>")
    assert "now protected" in w.say(S(200), f"!skip <@{S(300)}>")
    assert "now protected" in w.say(S(200), f"!skip role {S(77)}")
    reply = w.say(S(200), "!server mute")
    assert "Total Members: 5" in reply and "Successfully Muted: 2" in reply and "Skipped: 3" in reply
    muted = {i for i, m in w.m.items() if m.edit.await_count}
    assert muted == {OWNER_ID, S(500)}      # admin(self), skipped member 300 and skipped-role 400 untouched
    assert str(S(300)) in w.say(S(200), "!skip list")
    w.close()


def test_unmute_ignores_skips(tmp_path):
    w = World(tmp_path)
    w.say(OWNER_ID, f"!skip <@{S(300)}>")
    w.m[S(300)].voice.mute = True
    reply = w.say(OWNER_ID, "!server unmute")
    assert "Successfully Unmuted: 1" in reply
    w.m[S(300)].edit.assert_awaited_once()
    w.close()


def test_move_and_invalid_channel_and_incomplete_commands(tmp_path):
    w = World(tmp_path)
    assert "Successfully Moved: 4" in w.say(OWNER_ID, f"!move all {S(20)}")         # executor excluded
    assert "not a voice channel" in w.say(OWNER_ID, f"!move all {S(99)}")
    assert "Incomplete command" in w.say(OWNER_ID, "!move")
    assert "Usage" in w.say(OWNER_ID, "!move member")
    w.close()


def test_persistence_after_restart(tmp_path):
    w = World(tmp_path)
    w.say(OWNER_ID, f"!add admin <@{S(200)}>"); w.say(OWNER_ID, f"!skip <@{S(300)}>")
    path = str(tmp_path / "w.db")
    w.close()
    loop = asyncio.new_event_loop()
    db = Database(path); loop.run_until_complete(db.connect())
    from voiceguard.repo import Repository
    repo = Repository(db)
    assert loop.run_until_complete(repo.is_admin(GUILD_ID, S(200)))
    assert loop.run_until_complete(repo.get_exclusions(GUILD_ID)) == ({S(300)}, set())
    loop.run_until_complete(db.close()); loop.close()
