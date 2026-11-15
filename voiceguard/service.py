"""Voice moderation service: applies one action to many members and reports what happened."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import discord

from .exclusions import filter_targets

log = logging.getLogger("voiceguard.service")

OK, SKIPPED, FAILED = "ok", "skipped", "failed"
NOT_CONNECTED = 40032  # Discord error: "Target user is not connected to voice"

# action -> (title shown in the report, past tense used in "Successfully ...")
ACTIONS: dict[str, tuple[str, str]] = {
    "disconnect": ("Disconnect", "Disconnected"),
    "mute": ("Server Mute", "Muted"),
    "unmute": ("Server Unmute", "Unmuted"),
    "deafen": ("Server Deafen", "Deafened"),
    "undeafen": ("Server Undeafen", "Undeafened"),
    "move": ("Move", "Moved"),
}
# Reversing a restriction must never be blocked by the exclusion list.
BYPASS_EXCLUSIONS = {"unmute", "undeafen"}


@dataclass
class Report:
    action: str
    past: str
    total: int = 0
    success: int = 0
    skipped: int = 0
    failed: int = 0

    def format(self) -> str:
        return (
            "```\nVoice Moderation Report\n\n"
            f"Action: {self.action}\n"
            f"Total Members: {self.total}\n"
            f"Successfully {self.past}: {self.success}\n"
            f"Skipped: {self.skipped}\n"
            f"Failed: {self.failed}\n```"
        )


class VoiceService:
    def __init__(self, concurrency: int = 5):
        self.concurrency = concurrency

    async def run(self, action: str, members, executor_id: int, skip_members: set[int],
                  skip_roles: set[int], channel=None, reason: str = "VoiceGuard") -> Report:
        title, past = ACTIONS[action]
        eligible, protected = filter_targets(
            members, executor_id, skip_members, skip_roles, bypass=action in BYPASS_EXCLUSIONS)
        report = Report(title, past, total=len(eligible) + len(protected), skipped=len(protected))

        sem = asyncio.Semaphore(self.concurrency)

        async def one(member):
            async with sem:
                return await self._apply(action, member, channel, reason)

        for outcome in await asyncio.gather(*(one(m) for m in eligible)):
            if outcome == OK:
                report.success += 1
            elif outcome == SKIPPED:
                report.skipped += 1
            else:
                report.failed += 1
        return report

    @staticmethod
    async def _apply(action: str, member, channel, reason: str) -> str:
        voice = member.voice
        if voice is None or voice.channel is None:
            return SKIPPED  # left voice since the target list was built
        try:
            if action == "disconnect":
                await member.move_to(None, reason=reason)
            elif action == "mute":
                if voice.mute:
                    return SKIPPED
                await member.edit(mute=True, reason=reason)
            elif action == "unmute":
                if not voice.mute:
                    return SKIPPED
                await member.edit(mute=False, reason=reason)
            elif action == "deafen":
                if voice.deaf:
                    return SKIPPED
                await member.edit(deafen=True, reason=reason)
            elif action == "undeafen":
                if not voice.deaf:
                    return SKIPPED
                await member.edit(deafen=False, reason=reason)
            elif action == "move":
                if voice.channel.id == channel.id:
                    return SKIPPED
                await member.move_to(channel, reason=reason)
            return OK
        except discord.Forbidden:
            log.warning("forbidden: %s on member %s", action, member.id)
            return FAILED
        except discord.HTTPException as e:
            return SKIPPED if getattr(e, "code", None) == NOT_CONNECTED else FAILED
        except Exception:
            log.exception("unexpected error: %s on member %s", action, member.id)
            return FAILED
