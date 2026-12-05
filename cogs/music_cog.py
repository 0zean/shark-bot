import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future

import discord
from discord import app_commands
from discord.channel import CategoryChannel, ForumChannel
from discord.ext import commands, tasks

from schemas.track import Track
from services.music_service import MusicService
from utils.config import BotConfig
from utils.helper import convert_time

logger = logging.getLogger(__name__)

# Consecutive tracks that may fail to start before the queue is left alone.
_MAX_START_FAILURES = 3


def _log_failure(future: Future[None]) -> None:
    """Log an exception from work scheduled off the player thread, which nothing else awaits."""
    if not future.cancelled() and future.exception() is not None:
        logger.error("Advancing the queue failed", exc_info=future.exception())


class MusicBot(commands.Cog):
    """Cog that exposes music playback commands to Discord.

    All business logic is delegated to :class:`services.music_service.MusicService`.
    """

    def __init__(self, client: commands.Bot, config: BotConfig, music_service: MusicService) -> None:
        self.client: commands.Bot = client
        self.config: BotConfig = config
        self.music_service: MusicService = music_service
        self.last_channel: dict[int | None, discord.interactions.InteractionChannel | None] = {}
        self.check_inactivity.start()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _create_embed(self, guild: discord.Guild, track: Track, status: str) -> discord.Embed:
        """Build an embed for a track status message.

        Args:
            guild (discord.Guild): The guild the track is playing in (used to find the requester's colour).
            track (Track): The track to display.
            status (str): The status string shown as the embed title.

        Returns:
            discord.Embed: A formatted :class:`discord.Embed`.
        """
        requester = guild.get_member(track.requester_id) if track.requester_id else None
        embed = discord.Embed(
            title=status,
            description=f"**{track.title}** - `{convert_time(track.duration)}`",
            color=requester.color if requester else discord.Color.blurple(),
        )
        if track.thumbnail_url:
            embed.set_thumbnail(url=track.thumbnail_url)
        return embed

    async def _announce(self, guild_id: int, content: str | None = None, *, embed: discord.Embed | None = None) -> None:
        """Post to the text channel the guild last used a music command in.

        Announcements are best effort: a missing channel or a failed send is not an error.

        Args:
            guild_id (int): The Discord guild ID.
            content (str | None): Plain message text.
            embed (discord.Embed | None): An embed to send instead of text.
        """
        channel = self.last_channel.get(guild_id)
        if channel is None or isinstance(channel, (ForumChannel, CategoryChannel)):
            return
        try:
            if embed is not None:
                await channel.send(embed=embed)
            elif content is not None:
                await channel.send(content)
        except discord.HTTPException:
            logger.warning("Could not post to the music text channel", extra={"guild_id": guild_id})

    async def _ensure_voice(
        self, guild: discord.Guild, channel: discord.VoiceChannel | discord.StageChannel
    ) -> discord.VoiceClient | None:
        """Return the guild's voice client, joining ``channel`` if the bot is not in voice.

        Args:
            guild (discord.Guild): The guild to connect in.
            channel (discord.VoiceChannel | discord.StageChannel): The channel to join.

        Returns:
            discord.VoiceClient | None: The voice client, or ``None`` if the bot could not connect.
        """
        existing = guild.voice_client
        if isinstance(existing, discord.VoiceClient) and existing.is_connected():
            return existing
        try:
            # Deafened: the bot never listens, so Discord need not send it everyone's audio.
            return await channel.connect(self_deaf=True)
        except discord.ClientException:
            # Another /play started connecting first; share its client.
            existing = guild.voice_client
            return existing if isinstance(existing, discord.VoiceClient) else None
        except (TimeoutError, discord.DiscordException):
            logger.exception("Error connecting to voice channel", extra={"guild_id": guild.id})
            return None

    async def _teardown(self, guild: discord.Guild) -> None:
        """Leave voice in a guild and forget everything about it.

        The only way the bot disconnects. State is dropped *before* disconnecting:
        stopping the player fires its ``after`` callback, and that must find no
        session rather than start the next queued track on a dying connection.

        Args:
            guild (discord.Guild): The guild to leave.
        """
        self.music_service.close_session(guild.id)
        self.last_channel.pop(guild.id, None)
        if guild.voice_client:
            await guild.voice_client.disconnect(force=True)

    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        """Answer the user when a command fails unexpectedly, so no interaction is left hanging.

        Args:
            interaction (discord.Interaction): The interaction whose command failed.
            error (app_commands.AppCommandError): The error raised by the command.
        """
        logger.error("Unhandled error in /%s", interaction.command.name if interaction.command else "?", exc_info=error)
        message = "Something went wrong running that command."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass  # The interaction has expired; the error is already logged.

    async def cog_unload(self) -> None:
        """Cancel background tasks on cog unload."""
        self.check_inactivity.cancel()

    # ------------------------------------------------------------------
    # Background task – inactivity check
    # ------------------------------------------------------------------

    @tasks.loop(seconds=60)
    async def check_inactivity(self) -> None:
        """Disconnect from guilds that have been inactive for the configured period.

        Playing audio is activity. It is recorded on every tick, so a guild is only
        reported inactive once nothing has played for the whole period, however
        long or short the tracks were and whether or not their length is known.
        """
        for voice_client in self.client.voice_clients:
            if isinstance(voice_client, discord.VoiceClient) and voice_client.is_playing():
                self.music_service.update_activity(voice_client.guild.id)

        inactive_guilds = self.music_service.get_inactive_guilds()
        for guild_id in inactive_guilds:
            guild = self.client.get_guild(guild_id)
            if guild is None:
                # The bot is no longer in this guild; there is nothing to disconnect.
                self.music_service.close_session(guild_id)
                continue
            await self._teardown(guild)
            logger.info("Disconnected from %s due to inactivity", guild.name, extra={"guild_id": guild_id})

    @check_inactivity.before_loop
    async def before_check_inactivity(self) -> None:
        """Wait until the bot is ready before the inactivity loop starts."""
        await self.client.wait_until_ready()

    # ------------------------------------------------------------------
    # Slash commands
    # ------------------------------------------------------------------

    @app_commands.command(name="play", description="Play a song from YouTube, SoundCloud, or upload an audio file")
    @app_commands.describe(search="A YouTube search or a YouTube/SoundCloud link", file="An audio file to play")
    @app_commands.guild_only()
    async def play(
        self, interaction: discord.Interaction, search: str | None = None, file: discord.Attachment | None = None
    ) -> None:
        """Queue a track and start it if nothing is playing.

        Nothing is joined or queued until the track is known to be playable.

        Args:
            interaction (discord.Interaction): The Discord interaction.
            search (str | None): A YouTube/SoundCloud search query or URL.
            file (discord.Attachment | None): An optional audio attachment to play directly.
        """
        await interaction.response.defer()

        guild = interaction.guild
        user = interaction.user
        if guild is None or not isinstance(user, discord.Member):
            await interaction.followup.send("This command can only be used in a server!")
            return
        if not user.voice or not user.voice.channel:
            await interaction.followup.send("You need to be in a voice channel!")
            return
        voice_channel = user.voice.channel

        current = guild.voice_client
        if isinstance(current, discord.VoiceClient) and current.is_connected() and current.channel != voice_channel:
            await interaction.followup.send(f"I'm already in {current.channel.mention}. Join me there to queue tracks.")
            return

        if file:
            is_valid, error_msg = self.music_service.validate_file(file.filename, file.size)
            if not is_valid:
                await interaction.followup.send(error_msg or "Invalid file.")
                return

        track, error_msg = await self.music_service.extract_track_info(
            search=search,
            file_url=file.url if file else None,
            file_name=file.filename if file else None,
        )
        if not track:
            await interaction.followup.send(error_msg or "Unknown error extracting track")
            return
        track.requester_id = user.id

        voice_client = await self._ensure_voice(guild, voice_channel)
        if voice_client is None:
            self.music_service.discard_track(track)
            await interaction.followup.send("I couldn't join your voice channel. Please try again.")
            return

        # The session starts when the bot is in voice, so an idle bot is always tracked.
        session = self.music_service.open_session(guild.id)
        self.music_service.update_activity(guild.id)
        self.last_channel[guild.id] = interaction.channel

        starts_now = not voice_client.is_playing() and not session.queue
        self.music_service.add_to_queue(guild.id, track)

        status = "Now Playing 🎶" if starts_now else "Added to Queue 📝"
        await interaction.followup.send(embed=self._create_embed(guild, track, status))

        await self._start_next(guild, announce=False)

    async def _start_next(self, guild: discord.Guild, *, announce: bool) -> None:
        """Start the next queued track if the bot is connected and nothing is playing.

        The only place playback starts. It is called after every enqueue and after
        every track ends, and calling it when a track is already playing is a no-op,
        so the two callers cannot start two tracks or lose one. There is no ``await``
        between checking that nothing is playing and starting the player.

        Args:
            guild (discord.Guild): The guild to advance.
            announce (bool): Whether to post "Now Playing" / "Queue is empty" to the text channel.
        """
        # No session or no live connection means the bot has left or is leaving
        # (see _teardown); there is nothing to play and nothing to announce.
        voice_client = guild.voice_client
        if (
            self.music_service.get_session(guild.id) is None
            or not isinstance(voice_client, discord.VoiceClient)
            or not voice_client.is_connected()
            or voice_client.is_playing()
        ):
            return

        self.music_service.update_activity(guild.id)

        for _ in range(_MAX_START_FAILURES):
            track = self.music_service.next_track(guild.id)
            if track is None:
                if announce:
                    await self._announce(guild.id, "Queue is empty! 🕳️")
                return

            ffmpeg_opts = self.music_service.get_ffmpeg_options(track)
            try:
                source = discord.FFmpegOpusAudio(
                    track.url,
                    before_options=ffmpeg_opts.get("before_options"),
                    options=ffmpeg_opts.get("options"),
                )
                voice_client.play(source, after=self._after_playing(guild, track))
            except discord.ClientException:
                # FFmpeg could not be started, or the connection changed under us.
                # Neither is fixed by trying the same thing again immediately.
                logger.exception("Could not start %s", track.title, extra={"guild_id": guild.id})
                self.music_service.discard_track(track)
                await self._announce(guild.id, f"Couldn't play **{track.title}**, skipping it.")
                if not voice_client.is_connected() or voice_client.is_playing():
                    return
                continue

            if announce:
                await self._announce(guild.id, embed=self._create_embed(guild, track, status="Now Playing 🎶"))
            return

        logger.error("Giving up after %d tracks failed to start", _MAX_START_FAILURES, extra={"guild_id": guild.id})

    def _after_playing(self, guild: discord.Guild, track: Track) -> Callable[[Exception | None], None]:
        """Build the callback discord.py runs, on the player thread, when ``track`` stops.

        Args:
            guild (discord.Guild): The guild the track played in.
            track (Track): The track that was playing.
        """

        def after_playing(error: Exception | None) -> None:
            if error:
                logger.error("Error in playback of %s", track.title, exc_info=error)
            self.music_service.discard_track(track)
            future = asyncio.run_coroutine_threadsafe(self._start_next(guild, announce=True), self.client.loop)
            future.add_done_callback(_log_failure)

        return after_playing

    @app_commands.command(name="skip", description="Skip the current song")
    @app_commands.guild_only()
    async def skip(self, interaction: discord.Interaction) -> None:
        """Skip the currently playing track.

        Args:
            interaction (discord.Interaction): The Discord interaction.
        """
        if not interaction.guild or not interaction.guild_id:
            await interaction.response.send_message("This command can only be used in a server!")
            return

        self.music_service.update_activity(interaction.guild_id)

        voice_client = interaction.guild.voice_client
        if voice_client:
            self.last_channel[interaction.guild_id] = interaction.channel
        if isinstance(voice_client, discord.VoiceClient) and voice_client.is_playing():
            voice_client.stop()
            await interaction.response.send_message("⏭️ Skipped!")
        else:
            await interaction.response.send_message("Nothing is playing!")

    @app_commands.command(name="leave", description="Disconnect the bot from voice channel")
    @app_commands.guild_only()
    async def leave(self, interaction: discord.Interaction) -> None:
        """Disconnect the bot from the current voice channel and clear the queue.

        Args:
            interaction (discord.Interaction): The Discord interaction.
        """
        if not interaction.guild:
            await interaction.response.send_message("This command can only be used in a server!")
            return

        was_connected = interaction.guild.voice_client is not None
        await self._teardown(interaction.guild)
        if was_connected:
            await interaction.response.send_message("👋 Disconnected from voice channel!")
        else:
            await interaction.response.send_message("I'm not in a voice channel!")

    # ------------------------------------------------------------------
    # Event listeners
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        """Disconnect when the bot is left alone in a voice channel.

        Args:
            member (discord.Member): The guild member whose voice state changed.
            before (discord.VoiceState): The member's voice state before the change.
            after (discord.VoiceState): The member's voice state after the change.
        """
        if self.client.user and member.id == self.client.user.id and after.channel is None:
            # The bot was removed from voice (kicked, channel deleted, or our own
            # teardown). discord.py closes the connection; drop our state so the
            # old queue cannot resurface on the next /play.
            self.music_service.close_session(member.guild.id)
            self.last_channel.pop(member.guild.id, None)
            return

        if member.guild.voice_client is None:
            return

        # Refresh activity when a user joins the bot's channel
        if after.channel and after.channel.id == member.guild.voice_client.channel.id:  # type: ignore[union-attr,attr-defined]
            self.music_service.update_activity(member.guild.id)

        # Check if bot is alone after a short grace period
        voice_client = member.guild.voice_client
        if (
            isinstance(voice_client, discord.VoiceClient)
            and voice_client.is_connected()
            and len(voice_client.channel.members) <= 1  # type: ignore[union-attr]
        ):
            asyncio.create_task(self._handle_alone_in_channel(member.guild, voice_client))

    async def _handle_alone_in_channel(self, guild: discord.Guild, voice_client: discord.VoiceClient) -> None:
        """Disconnect and notify after a 5-second grace period if still alone.

        Args:
            guild (discord.Guild): The guild the bot is connected to.
            voice_client (discord.VoiceClient): The active voice client for the guild.
        """
        await asyncio.sleep(5)

        # Re-check after the grace period - a user may have rejoined
        if not voice_client.is_connected() or len(voice_client.channel.members) > 1:  # type: ignore[union-attr]  # discord.py stubs gap
            return

        logger.info("Disconnecting from %s - bot was left alone", guild.name, extra={"guild_id": guild.id})

        await self._announce(guild.id, "Disconnecting because I was left alone in the voice channel! 👋")

        await self._teardown(guild)
