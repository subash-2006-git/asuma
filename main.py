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

from tempvoice.cog import ControlPanel, TempVoiceCog
from tempvoice.db import Database
from tempvoice.manager import TempVoiceManager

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
        self.add_view(ControlPanel())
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
            return web.json_response({"status": "ok", "ready": self.is_ready()})

        app = web.Application()
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", int(port)).start()
        log.info("health server on :%s", port)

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
async def on_ready():
    log.info("logged in as %s (%s guilds)", bot.user, len(bot.guilds))


if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN is not set (copy .env.example to .env)")
    bot.run(token, log_handler=None)
