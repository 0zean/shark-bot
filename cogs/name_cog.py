import logging

import discord
from discord import app_commands
from discord.ext import commands

from services.name_service import NameService
from utils.config import BotConfig

logger = logging.getLogger(__name__)

# Channel types that hold messages and support bulk deletion.
_PURGEABLE = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.Thread)


class NameChanger(commands.Cog):
    """Cog for nickname management and channel cleanup commands."""

    def __init__(self, client: commands.Bot, config: BotConfig, name_service: NameService) -> None:
        self.client: commands.Bot = client
        self.config: BotConfig = config
        self.name_service = name_service

    @app_commands.command(name="name", description="Changes username to randomized one.")
    @app_commands.guild_only()
    async def name(self, interaction: discord.Interaction) -> None:
        """Change the invoking user's nickname to a randomly generated one.

        Args:
            interaction (discord.Interaction): The Discord interaction.
        """
        await interaction.response.defer()

        member = interaction.user
        if not isinstance(member, discord.Member):
            await interaction.followup.send("This command can only be used in a server!")
            return

        nickname = self.name_service.generate_random_nickname()
        try:
            await member.edit(nick=nickname)
        except discord.Forbidden:
            # Discord never lets a bot rename the server owner or anyone ranked above it.
            await interaction.followup.send("I'm not allowed to change your nickname! 😭")
            return
        except discord.HTTPException:
            logger.exception("Error changing nickname", extra={"user_id": member.id, "guild_id": member.guild.id})
            await interaction.followup.send("Couldn't change your name! 😭")
            return

        logger.info(
            "Changed nickname for user %s", member.id, extra={"user_id": member.id, "guild_id": member.guild.id}
        )
        await interaction.followup.send(f"Changed your nickname to: `{nickname}`")

    @app_commands.command(name="clean", description="Remove bot messages from the channel (default: 100)")
    @app_commands.describe(limit="How many recent messages to look through (1-500)")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def clean(self, interaction: discord.Interaction, limit: app_commands.Range[int, 1, 500] = 100) -> None:
        """Delete bot-authored messages from the current channel.

        The reply is ephemeral, so it is not one of the messages being cleaned and
        leaves nothing behind to tidy up.

        Args:
            interaction (discord.Interaction): The Discord interaction.
            limit (int): Maximum number of messages to scan. Defaults to 100.
        """
        await interaction.response.defer(ephemeral=True)

        channel = interaction.channel
        if not isinstance(channel, _PURGEABLE):
            await interaction.followup.send("This command can't be used in this kind of channel!", ephemeral=True)
            return

        try:
            deleted = await channel.purge(limit=limit, check=lambda m: m.author == self.client.user)
        except discord.Forbidden:
            await interaction.followup.send("I don't have permission to delete messages!", ephemeral=True)
            return
        except discord.HTTPException:
            logger.exception("Error deleting messages", extra={"channel_id": channel.id})
            await interaction.followup.send("An error occurred while deleting messages.", ephemeral=True)
            return

        logger.info("Purged %d bot messages", len(deleted), extra={"channel_id": channel.id})
        await interaction.followup.send(f"Deleted `{len(deleted)}` messages! 🧹", ephemeral=True)
