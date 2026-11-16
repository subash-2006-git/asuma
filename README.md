# Soul Society TempVoice Bot

Join-to-Create temporary voice channels (Python, discord.py 2.x, SQLite).

## Run
```
python -m venv .venv && .venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # set DISCORD_TOKEN
.venv\Scripts\python main.py
```
Then in your server run `/tempvoice setup` (needs Manage Server). It is the **only slash command**: it
configures Join to Create and posts the control panel in a text channel (`#tempvoice-panel`, created if you
don't pick one). Members control their rooms **only through the panel**, which is also posted inside every
new room's own chat. Admins (Manage Server) can change the panel's title and description with the
**Edit Text** button on the channel panel; the text is saved per server and used for all new panels.

## VoiceGuard (voice moderation)
Text commands (prefix `!` or `.` from `PREFIXES`, or an @mention of the bot). Target = nothing / `all`
(everyone in your voice channel), `@member`, or `role @Role`.

| Command | Does |
|---|---|
| `disconnect [target]` | disconnect from voice |
| `server mute\|unmute\|deafen\|undeafen [target]` | server mute / deafen (unmute and undeafen ignore skips) |
| `move all <channel>` / `move member @m <channel>` / `move role @R <channel>` | move members |
| `skip @m` / `skip role @R` / `unskip ...` / `skip list` | protected members and roles |
| `add admin @m` / `remove admin @m` / `admins` | admin list (add/remove: owner only) |
| `help` | command list |

Who can use it: server owner and bot owner/team (full access), custom admins (everything except managing
admins). Everyone else gets **no reply**. The command issuer and anyone on the skip lists are never affected
by disconnect / mute / deafen / move. Each run replies with a report (total, successful, skipped, failed)
and is logged to `moderation_logs`.

**Setup:** in the Developer Portal enable **Server Members Intent** and **Message Content Intent**
(Bot -> Privileged Gateway Intents) *before* deploying this version, or the bot cannot log in. Re-invite with
Mute Members, Deafen Members and Read Message History added (permission integer `29428752`).

Tests: `pip install -r requirements-dev.txt` then `python -m pytest tests`.

## Bot permissions
View Channels, Manage Channels, Move Members, Connect, Send Messages, Embed Links,
Use Application Commands, plus Mute Members, Deafen Members and Read Message History for VoiceGuard.
No Administrator. Intents: `guilds`, `voice_states`, and the privileged `members` and `message_content`
(VoiceGuard). Invite with scopes `bot applications.commands`.

## Troubleshooting: 429 "blocked ... global rate limits"
Discord blocks some shared hosting IPs (Render's free tier is a common one). The bot then logs
`Discord is blocking this IP` and retries with a growing delay instead of crash-looping (restarts only make
the block last longer). `/health` stays 200 while it waits (`ready: false` in the JSON); `/ready` is 503
until Discord is connected. Fixes: wait (blocks usually clear within an hour), avoid redeploying repeatedly,
set `DISCORD_PROXY`, or run the bot on a host with a dedicated IP.

## Layout
- `main.py` – bot bootstrap, command sync, persistent panel registration
- `tempvoice/db.py` – SQLite schema (`guild_config`, `temporary_channels`, `channel_permissions`)
- `tempvoice/manager.py` – creation, cleanup timers, ownership, permit/reject, restart reconcile
- `tempvoice/cog.py` – `/tempvoice …` commands, button control panel, gateway listeners
- `voiceguard/` – VoiceGuard: `parser`, `resolver`, `permissions`, `exclusions`, `service`, `repo`, `handlers`, `cog`

## Behaviour notes
- Empty temp channels are deleted after `cleanup_delay` seconds; cancelled if someone joins.
- Owner leaves: `ownership_mode=transfer` hands off to a remaining member; `claim` lets
  anyone present run `/tempvoice claim`.
- Only channels recorded in the DB are ever deleted, so permanent channels are safe.
- On restart the bot reconciles DB vs. Discord (drops stale rows, re-schedules cleanup, fixes owners).
- Guards: per-guild cap (`MAX_CHANNELS_PER_GUILD`), per-user create cooldown, name sanitising.
- Not covered by the HLD, so left out: per-channel region, role-based features.
