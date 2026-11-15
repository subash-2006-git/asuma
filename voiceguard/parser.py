"""Command parser: message text -> ParsedCommand. Pure (no discord objects), so it is easy to test."""
from __future__ import annotations

from dataclasses import dataclass

# Command path (lower-case words) -> command key. Longest path wins.
COMMAND_PATHS: dict[tuple[str, ...], str] = {
    ("disconnect",): "disconnect",
    ("server", "mute"): "server_mute",
    ("server", "unmute"): "server_unmute",
    ("server", "deafen"): "server_deafen",
    ("server", "undeafen"): "server_undeafen",
    ("move", "all"): "move_all",
    ("move", "member"): "move_member",
    ("move", "role"): "move_role",
    ("skip", "list"): "skip_list",
    ("skip",): "skip",
    ("unskip",): "unskip",
    ("add", "admin"): "add_admin",
    ("remove", "admin"): "remove_admin",
    ("admins",): "admins",
    ("help",): "help",
    # Group words on their own: handled as "incomplete command" (usage reply for authorized users).
    ("server",): "server",
    ("move",): "move",
    ("add",): "add",
    ("remove",): "remove",
}


@dataclass(frozen=True)
class ParsedCommand:
    key: str
    args: list[str]
    prefix: str  # what the user typed to invoke us ("!", ".", or "@mention"), used in usage replies


def strip_invocation(content: str, prefixes: list[str], bot_id: int | None) -> tuple[str, str] | None:
    """Return (remainder, prefix_used) if the message starts with a prefix or a bot mention."""
    content = content.strip()
    if bot_id is not None:
        for mention in (f"<@{bot_id}>", f"<@!{bot_id}>"):
            if content.startswith(mention):
                return content[len(mention):].strip(), "@mention"
    for prefix in sorted(prefixes, key=len, reverse=True):
        if prefix and content.startswith(prefix):
            return content[len(prefix):], prefix
    return None


def parse(content: str, prefixes: list[str], bot_id: int | None = None) -> ParsedCommand | None:
    """Parse a message. Returns None when it is not one of our commands (caller ignores it silently)."""
    stripped = strip_invocation(content, prefixes, bot_id)
    if stripped is None:
        return None
    rest, prefix = stripped
    if prefix != "@mention" and rest[:1].isspace():
        return None  # "! hello" is chat, not a command; text prefixes must touch the command word
    words = rest.split()
    if not words:
        return None
    head = [w.lower() for w in words[:2]]
    for size in (2, 1):
        if len(head) >= size:
            key = COMMAND_PATHS.get(tuple(head[:size]))
            if key:
                return ParsedCommand(key=key, args=words[size:], prefix=prefix)
    return None
