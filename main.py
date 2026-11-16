"""Soul Society TempVoice Bot entry point."""
from __future__ import annotations

import asyncio
import logging
import os

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from tempvoice.cog import TempVoiceCog
from tempvoice.panel import ControlPanel
from tempvoice.db import Database
from tempvoice.manager import TempVoiceManager
from voiceguard.cog import VoiceGuardCog

load_dotenv()
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tempvoice")


class TempVoiceBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        # VoiceGuard text commands: Server Members + Message Content are privileged intents and must
        # also be enabled in the Discord Developer Portal.
        intents.members = True
        intents.guild_messages = True
        intents.message_content = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.db = Database(os.getenv("DATABASE_PATH", "tempvoice.db"), url=os.getenv("DATABASE_URL"))
        self.tv = TempVoiceManager(
            self, self.db,
            max_channels=int(os.getenv("MAX_CHANNELS_PER_GUILD", "50")),
            create_cooldown=float(os.getenv("CREATE_COOLDOWN", "5")))

    async def setup_hook(self):
        await self.db.connect()
        await self._start_health_server()
        await self.add_cog(TempVoiceCog(self))
        prefixes = [p.strip() for p in os.getenv("PREFIXES", "!,.").split(",") if p.strip()]
        await self.add_cog(VoiceGuardCog(self, self.db, prefixes))
        self.add_view(ControlPanel(show_edit=True))
        dev_guild = os.getenv("DEV_GUILD_ID")
        if dev_guild:
            guild = discord.Object(int(dev_guild))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def _start_health_server(self):
        """Render web services must bind $PORT; an external pinger hits /health to keep it awake."""
        port = os.getenv("PORT")
        if not port:
            return

        async def health(_):
            ready = self.is_ready()
            return web.json_response({"status": "ok" if ready else "starting", "ready": ready},
                                     status=200 if ready else 503)

        app = web.Application()
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", int(port)).start()
        log.info("health server on :%s", port)

    async def on_message(self, message):
        # We don't use discord.py's text-command framework (VoiceGuard has its own parser); skipping
        # process_commands avoids "command not found" noise. Cog listeners still receive the event.
        return

    async def close(self):
        if getattr(self, "_runner", None):
            await self._runner.cleanup()
        await super().close()
        await self.db.close()


bot = TempVoiceBot()


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    log.exception("command error", exc_info=error)
    msg = "❌ Something went wrong."
    if isinstance(error, app_commands.MissingPermissions):
        msg = "❌ You lack the required permissions."
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


@bot.event
async def on_disconnect():
    log.warning("gateway disconnected")


@bot.event
async def on_resumed():
    log.info("gateway session resumed")


@bot.event
async def on_error(event_method, *args, **kwargs):
    log.exception("unhandled error in %s", event_method)


@bot.event
async def on_ready():
    log.info("logged in as %s (%s guilds)", bot.user, len(bot.guilds))


if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN is not set (copy .env.example to .env)")
    bot.run(token, log_handler=None)
