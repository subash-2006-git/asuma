"""Exclusion engine: decides which members a moderation action must leave alone."""
from __future__ import annotations

from typing import Iterable


def is_protected(member, skip_members: set[int], skip_roles: set[int]) -> bool:
    if member.id in skip_members:
        return True
    return any(role.id in skip_roles for role in member.roles)


def filter_targets(members: Iterable, executor_id: int, skip_members: set[int],
                   skip_roles: set[int], bypass: bool = False) -> tuple[list, list]:
    """Split members into (eligible, protected). Duplicates are dropped, order is kept.

    The executor is always protected, as is anyone on the exclusion lists. `bypass=True` (unmute /
    undeafen) skips every rule so existing restrictions can always be reversed.
    """
    eligible, protected, seen = [], [], set()
    for member in members:
        if member.id in seen:
            continue
        seen.add(member.id)
        if not bypass and (member.id == executor_id or is_protected(member, skip_members, skip_roles)):
            protected.append(member)
        else:
            eligible.append(member)
    return eligible, protected
