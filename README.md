# Soul Society TempVoice Bot

Join-to-Create temporary voice channels (Python, discord.py 2.x, SQLite).

## Run
```
python -m venv .venv && .venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # set DISCORD_TOKEN
.venv\Scripts\python main.py
```
Then in your server run `/tempvoice setup` (needs Manage Server).

## Bot permissions
View Channels, Manage Channels, Move Members, Connect, Send Messages, Embed Links,
Use Application Commands. No Administrator and no privileged intents are needed
(only `guilds` + `voice_states`). Invite with scopes `bot applications.commands`.

## Layout
- `main.py` – bot bootstrap, command sync, persistent panel registration
- `tempvoice/db.py` – SQLite schema (`guild_config`, `temporary_channels`, `channel_permissions`)
- `tempvoice/manager.py` – creation, cleanup timers, ownership, permit/reject, restart reconcile
- `tempvoice/cog.py` – `/tempvoice …` commands, button control panel, gateway listeners

## Behaviour notes
- Empty temp channels are deleted after `cleanup_delay` seconds; cancelled if someone joins.
- Owner leaves: `ownership_mode=transfer` hands off to a remaining member; `claim` lets
  anyone present run `/tempvoice claim`.
- Only channels recorded in the DB are ever deleted, so permanent channels are safe.
- On restart the bot reconciles DB vs. Discord (drops stale rows, re-schedules cleanup, fixes owners).
- Guards: per-guild cap (`MAX_CHANNELS_PER_GUILD`), per-user create cooldown, name sanitising.
- Not covered by the HLD, so left out: per-channel region, role-based features.
