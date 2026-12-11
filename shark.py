import asyncio
import logging
import os

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from cogs.icons import sync_icons
from cogs.music_cog import MusicBot
from cogs.name_cog import NameChanger
from extractors.youtube_extractor import reset_download_dir
from services.music_service import MusicService
from services.name_service import NameService
from utils.config import BotConfig
from utils.helper import load_config

logger = logging.getLogger("shark_bot")

# Attributes every LogRecord has; anything else on a record was passed via ``extra=``.
_STANDARD_RECORD_FIELDS = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class ContextFormatter(logging.Formatter):
    """Formatter that appends ``extra=`` fields (guild_id, user_id, ...) to the line."""

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        context = " ".join(f"{k}={v}" for k, v in vars(record).items() if k not in _STANDARD_RECORD_FIELDS)
        return f"{line} [{context}]" if context else line


def configure_logging() -> None:
    """Send all logging, including discord.py's and yt-dlp's, to stderr in one format."""
    handler = logging.StreamHandler()
    handler.setFormatter(ContextFormatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def build_intents() -> discord.Intents:
    """Return the gateway intents the bot needs, and no more.

    The bot is driven by slash commands, which need no intent. ``guilds`` keeps the
    guild and channel cache; ``voice_states`` tells it who is in its voice channel.
    Message events are not subscribed to, so no privileged intent is required.
    """
    intents = discord.Intents.none()
    intents.guilds = True
    intents.voice_states = True
    return intents


class BotClient(commands.Bot):
    """Main bot client. Loads cogs and syncs slash commands on startup."""

    def __init__(self, config: BotConfig) -> None:
        super().__init__(
            # A prefix is mandatory for commands.Bot; mentions need no message-content intent.
            command_prefix=commands.when_mentioned,
            intents=build_intents(),
            # No message events are received, so there is nothing to cache.
            max_messages=None,
        )
        self.config = config

    async def setup_hook(self) -> None:
        """Called by discord.py before the bot connects. Registers cogs."""
        reset_download_dir()

        icons = await sync_icons(self)
        await self.add_cog(MusicBot(self, music_service=MusicService(self.config), icons=icons))
        await self.add_cog(NameChanger(self, name_service=NameService()))
        self.tree.error(self.on_app_command_error)
        # Syncing on every start is simple and well inside Discord's limits for a bot
        # that restarts a few times a month. Move it behind a command if that changes.
        await self.tree.sync()

    async def on_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        """Answer the user when any slash command fails, so no interaction is left hanging.

        Args:
            interaction (discord.Interaction): The interaction whose command failed.
            error (app_commands.AppCommandError): The error raised by the command.
        """
        if isinstance(error, app_commands.CheckFailure):
            message = "You can't use that command here."
        else:
            logger.error(
                "Unhandled error in /%s", interaction.command.name if interaction.command else "?", exc_info=error
            )
            message = "Something went wrong running that command."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass  # The interaction has expired; the error is already logged.

    async def on_ready(self) -> None:
        """Fired once the bot is connected and ready."""
        if self.user:
            logger.info("Logged in as %s (ID: %s)", self.user, self.user.id)


async def main() -> None:
    """Entry point: validates token then starts the bot."""
    load_dotenv()
    configure_logging()

    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError(
            "DISCORD_TOKEN environment variable is missing or empty. Set it in your .env file before starting the bot."
        )

    async with BotClient(BotConfig(load_config())) as client:
        await client.start(token)


if __name__ == "__main__":
    asyncio.run(main())
