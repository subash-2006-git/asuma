import asyncio
import types

import discord

from voiceguard.exclusions import filter_targets, is_protected
from voiceguard.parser import parse
from voiceguard.service import VoiceService

BOT_ID = 4242
PREFIXES = ["!", "."]


# ---------------------------------------------------------------- parser
def test_prefix_and_mention_invocation():
    assert parse("!disconnect all", PREFIXES, BOT_ID).key == "disconnect"
    assert parse(".disconnect all", PREFIXES, BOT_ID).args == ["all"]
    assert parse(f"<@{BOT_ID}> help", PREFIXES, BOT_ID).key == "help"
    assert parse(f"<@!{BOT_ID}> help", PREFIXES, BOT_ID).prefix == "@mention"


def test_longest_match_and_case_insensitive_command():
    assert parse("!SERVER Mute", PREFIXES).key == "server_mute"
    assert parse("!skip list", PREFIXES).key == "skip_list"
    cmd = parse("!skip <@123>", PREFIXES)
    assert (cmd.key, cmd.args) == ("skip", ["<@123>"])
    assert parse("!move role <@&5> 99", PREFIXES).args == ["<@&5>", "99"]
    assert parse("!add admin <@9>", PREFIXES).key == "add_admin"


def test_incomplete_group_commands_are_recognised():
    assert parse("!server", PREFIXES).key == "server"
    assert parse("!move", PREFIXES).key == "move"


def test_non_commands_are_ignored():
    for text in ["hello", "!", "!unknowncmd", "... wait", "<@999> help", "! disconnect", ""]:
        assert parse(text, PREFIXES, BOT_ID) is None, text
    assert parse("server mute", PREFIXES) is None  # no prefix


# ---------------------------------------------------------------- exclusions
def member(uid, *role_ids):
    return types.SimpleNamespace(id=uid, roles=[types.SimpleNamespace(id=r) for r in role_ids])


def test_is_protected():
    assert is_protected(member(1), {1}, set())
    assert is_protected(member(2, 50), set(), {50})
    assert not is_protected(member(3, 51), {1}, {50})


def test_filter_targets_rules():
    members = [member(1), member(2), member(3, 50), member(4), member(4)]
    eligible, protected = filter_targets(members, executor_id=1, skip_members={2}, skip_roles={50})
    assert [m.id for m in eligible] == [4]                    # duplicate 4 collapsed
    assert sorted(m.id for m in protected) == [1, 2, 3]       # executor + skipped member + skipped role


def test_bypass_ignores_all_rules():
    members = [member(1), member(2), member(3, 50)]
    eligible, protected = filter_targets(members, 1, {2}, {50}, bypass=True)
    assert [m.id for m in eligible] == [1, 2, 3] and protected == []


# ---------------------------------------------------------------- service
class FakeMember:
    def __init__(self, uid, roles=(), in_voice=True, muted=False, deaf=False, channel_id=10, raises=None):
        self.id = uid
        self.roles = [types.SimpleNamespace(id=r) for r in roles]
        self.voice = types.SimpleNamespace(channel=types.SimpleNamespace(id=channel_id), mute=muted, deaf=deaf) \
            if in_voice else None
        self.raises = raises
        self.calls = []

    async def move_to(self, channel, reason=None):
        if self.raises:
            raise self.raises
        self.calls.append(("move", getattr(channel, "id", None)))

    async def edit(self, **kw):
        if self.raises:
            raise self.raises
        self.calls.append(("edit", kw.get("mute"), kw.get("deafen")))


def http_error(cls, code=None):
    resp = types.SimpleNamespace(status=403 if cls is discord.Forbidden else 400, reason="x")
    return cls(resp, {"code": code, "message": "err"} if code else "err")


def run(action, members, **kw):
    kw.setdefault("executor_id", 1)
    kw.setdefault("skip_members", set())
    kw.setdefault("skip_roles", set())
    return asyncio.run(VoiceService().run(action, members, **kw))


def test_mute_counts_and_exclusions():
    members = [FakeMember(1), FakeMember(2), FakeMember(3, roles=[50]), FakeMember(4), FakeMember(5, muted=True)]
    r = run("mute", members, skip_members={2}, skip_roles={50})
    assert (r.total, r.success, r.skipped, r.failed) == (5, 1, 4, 0)  # 4 ok; 1,2,3 protected; 5 already muted
    assert members[3].calls == [("edit", True, None)]
    assert members[0].calls == [] and members[1].calls == [] and members[2].calls == []
    assert "Successfully Muted: 1" in r.format() and "Action: Server Mute" in r.format()


def test_unmute_bypasses_exclusions_and_skips_unmuted():
    members = [FakeMember(1, muted=True), FakeMember(2, muted=True), FakeMember(3)]
    r = run("unmute", members, skip_members={1, 2})
    assert (r.success, r.skipped) == (2, 1)
    assert members[0].calls == [("edit", False, None)]


def test_one_failure_does_not_abort_batch():
    members = [FakeMember(2), FakeMember(3, raises=http_error(discord.Forbidden)), FakeMember(4)]
    r = run("disconnect", members)
    assert (r.total, r.success, r.failed) == (3, 2, 1)


def test_left_voice_and_not_connected_error_are_skipped():
    members = [FakeMember(2, in_voice=False), FakeMember(3, raises=http_error(discord.HTTPException, 40032))]
    r = run("disconnect", members)
    assert (r.success, r.skipped, r.failed) == (0, 2, 0)


def test_move_skips_members_already_in_destination():
    dest = types.SimpleNamespace(id=99)
    members = [FakeMember(2, channel_id=10), FakeMember(3, channel_id=99)]
    r = run("move", members, channel=dest)
    assert (r.success, r.skipped) == (1, 1)
    assert members[0].calls == [("move", 99)]
