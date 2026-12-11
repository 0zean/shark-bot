import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from functools import partial
from typing import Any

import discord
from discord import app_commands
from discord.channel import CategoryChannel, ForumChannel
from discord.ext import commands, tasks

from cogs.audio_source import PositionedAudio
from cogs.icons import Icons
from cogs.player_view import ControlError, NowPlayingCard, PanelState
from schemas.effects import Effects
from schemas.track import Track
from services.music_service import MusicService
from utils.helper import convert_time

logger = logging.getLogger(__name__)

# Consecutive tracks that may fail to start before the queue is left alone.
_MAX_START_FAILURES = 3
# Seconds between effect changes in a guild; each change starts an FFmpeg process.
_EFFECT_COOLDOWN = 1.0
# With less than this left of a track, a changed effect waits for the next track.
_RESTART_MARGIN = 2.0
# How long a replaced source is kept alive, so the player thread is never mid-read on a dead one.
_REPLACED_SOURCE_GRACE = 0.5
# Seconds between redraws of a "Now Playing" card's progress bar: one message edit per playing guild.
_PROGRESS_INTERVAL = 10

# Sends one message for the player and returns it, or ``None`` if it could not be sent.
Sender = Callable[..., Awaitable[discord.Message | None]]


def _present(**kwargs: Any) -> dict[str, Any]:
    """Drop the arguments that are ``None``: discord.py's send methods want those left out, not passed."""
    return {name: value for name, value in kwargs.items() if value is not None}


def _is_busy(voice_client: discord.VoiceClient) -> bool:
    """Whether the voice client has a track in progress, playing or paused."""
    return voice_client.is_playing() or voice_client.is_paused()


def _log_failure(future: Future[None]) -> None:
    """Log an exception from work scheduled off the player thread, which nothing else awaits."""
    if not future.cancelled() and future.exception() is not None:
        logger.error("Advancing the queue failed", exc_info=future.exception())


class MusicBot(commands.Cog):
    """Cog that exposes music playback commands to Discord.

    All business logic is delegated to :class:`services.music_service.MusicService`.
    """

    def __init__(self, client: commands.Bot, music_service: MusicService, icons: Icons | None = None) -> None:
        self.client: commands.Bot = client
        self.music_service: MusicService = music_service
        self.icons: Icons = icons or Icons()
        self.last_channel: dict[int | None, discord.interactions.InteractionChannel | None] = {}
        # The one live "Now Playing" card per guild; older ones have had their buttons removed.
        self._panels: dict[int, NowPlayingCard] = {}
        self.check_inactivity.start()
        self.update_progress.start()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _requester_colour(guild: discord.Guild, track: Track) -> discord.Colour:
        """Return the colour of the member who queued ``track``, or a default if they are unknown."""
        requester = guild.get_member(track.requester_id) if track.requester_id else None
        return requester.color if requester else discord.Color.blurple()

    def _create_embed(self, guild: discord.Guild, track: Track, status: str) -> discord.Embed:
        """Build an embed for a track status message.

        Args:
            guild (discord.Guild): The guild the track is playing in (used to find the requester's colour).
            track (Track): The track to display.
            status (str): The status string shown as the embed title.

        Returns:
            discord.Embed: A formatted :class:`discord.Embed`.
        """
        embed = discord.Embed(
            title=status,
            description=f"**{track.title}** - `{convert_time(track.duration)}`",
            color=self._requester_colour(guild, track),
        )
        if track.thumbnail_url:
            embed.set_thumbnail(url=track.thumbnail_url)
        return embed

    async def _announce(
        self,
        guild_id: int,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
    ) -> discord.Message | None:
        """Post to the text channel the guild last used a music command in.

        Announcements are best effort: a missing channel or a failed send is not an error.

        Args:
            guild_id (int): The Discord guild ID.
            content (str | None): Plain message text.
            embed (discord.Embed | None): An embed to send.
            view (discord.ui.View | None): Buttons to attach.

        Returns:
            discord.Message | None: The message, or ``None`` if nothing was posted.
        """
        channel = self.last_channel.get(guild_id)
        if channel is None or isinstance(channel, (ForumChannel, CategoryChannel)):
            return None
        try:
            return await channel.send(**_present(content=content, embed=embed, view=view))
        except discord.HTTPException:
            logger.warning("Could not post to the music text channel", extra={"guild_id": guild_id})
            return None

    @staticmethod
    def _followup_sender(interaction: discord.Interaction) -> Sender:
        """Return a sender that answers ``interaction`` instead of posting to the music channel."""

        async def send(
            content: str | None = None, *, embed: discord.Embed | None = None, view: discord.ui.View | None = None
        ) -> discord.Message | None:
            return await interaction.followup.send(wait=True, **_present(content=content, embed=embed, view=view))

        return send

    async def _retire_panel(self, guild_id: int) -> None:
        """Remove the buttons from the guild's "Now Playing" card, if it has one.

        Args:
            guild_id (int): The Discord guild ID.
        """
        panel = self._panels.pop(guild_id, None)
        if panel is not None:
            await panel.retire()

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
        await self._retire_panel(guild.id)

    async def cog_unload(self) -> None:
        """Cancel background tasks on cog unload."""
        self.check_inactivity.cancel()
        self.update_progress.cancel()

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

    @tasks.loop(seconds=_PROGRESS_INTERVAL)
    async def update_progress(self) -> None:
        """Move the progress bar on every "Now Playing" card whose track is playing.

        Paused tracks are skipped: their bar is already where it should be.
        """
        for guild_id, panel in list(self._panels.items()):
            guild = self.client.get_guild(guild_id)
            voice_client = guild.voice_client if guild else None
            if (
                guild is not None
                and panel.shows_progress
                and isinstance(voice_client, discord.VoiceClient)
                and voice_client.is_playing()
            ):
                await self.refresh_card(guild)

    @update_progress.before_loop
    async def before_update_progress(self) -> None:
        """Wait until the bot is ready before the progress loop starts."""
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

        starts_now = not _is_busy(voice_client) and not session.queue
        self.music_service.add_to_queue(guild.id, track)

        if starts_now:
            # The reply to this command is whatever starting the track has to say.
            await self._start_next(guild, send=self._followup_sender(interaction))
        else:
            await interaction.followup.send(embed=self._create_embed(guild, track, "Added to Queue 📝"))
            await self._start_next(guild)

    async def _start_next(self, guild: discord.Guild, *, send: Sender | None = None) -> None:
        """Start the next queued track if the bot is connected and no track is in progress.

        The only place playback starts. It is called after every enqueue and after
        every track ends, and calling it when a track is already in progress is a no-op,
        so the two callers cannot start two tracks or lose one. There is no ``await``
        between checking that nothing is in progress and starting the player.

        Args:
            guild (discord.Guild): The guild to advance.
            send (Sender | None): Where "Now Playing" and the like are posted; the music text channel by default.
        """
        # No session or no live connection means the bot has left or is leaving
        # (see _teardown); there is nothing to play and nothing to announce.
        voice_client = guild.voice_client
        if (
            self.music_service.get_session(guild.id) is None
            or not isinstance(voice_client, discord.VoiceClient)
            or not voice_client.is_connected()
            or _is_busy(voice_client)
        ):
            return

        if send is None:
            send = partial(self._announce, guild.id)
        self.music_service.update_activity(guild.id)

        for _ in range(_MAX_START_FAILURES):
            track = self.music_service.next_track(guild.id)
            if track is None:
                await self._retire_panel(guild.id)
                await send("Queue is empty! 🕳️")
                return

            try:
                source = self._make_source(track, self.music_service.effects_for(guild.id, track))
                voice_client.play(source, after=self._after_playing(guild, track))
            except discord.ClientException:
                # FFmpeg could not be started, or the connection changed under us.
                # Neither is fixed by trying the same thing again immediately.
                logger.exception("Could not start %s", track.title, extra={"guild_id": guild.id})
                self.music_service.discard_track(track)
                await send(f"Couldn't play **{track.title}**, skipping it.")
                if not voice_client.is_connected() or _is_busy(voice_client):
                    return
                continue

            await self._retire_panel(guild.id)
            panel = NowPlayingCard(
                self,
                track,
                self._panel_state_for(guild.id, track, paused=False, position=0.0),
                colour=self._requester_colour(guild, track),
                icons=self.icons,
            )
            panel.message = await send(view=panel)
            if panel.message is None:
                panel.stop()
            else:
                self._panels[guild.id] = panel
            return

        await self._retire_panel(guild.id)
        logger.error("Giving up after %d tracks failed to start", _MAX_START_FAILURES, extra={"guild_id": guild.id})

    def _make_source(self, track: Track, effects: Effects, start: float = 0.0) -> PositionedAudio:
        """Start FFmpeg on a track.

        Args:
            track (Track): The track to play.
            effects (Effects): The effects to play it with.
            start (float): Seconds into the track to start at.

        Raises:
            discord.ClientException: FFmpeg could not be started.
        """
        options = self.music_service.get_ffmpeg_options(track, effects, start)
        return PositionedAudio(
            track,
            start=start,
            speed=effects.speed,
            before_options=options.get("before_options"),
            options=options.get("options"),
        )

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
            future = asyncio.run_coroutine_threadsafe(self._start_next(guild), self.client.loop)
            future.add_done_callback(_log_failure)

        return after_playing

    # ------------------------------------------------------------------
    # Player controls (used by the control panel's buttons and by /skip)
    # ------------------------------------------------------------------

    def _current(self, guild: discord.Guild) -> tuple[discord.VoiceClient, PositionedAudio]:
        """Return the guild's voice client and the source of the track in progress.

        Raises:
            ControlError: Nothing is playing or paused.
        """
        voice_client = guild.voice_client
        if isinstance(voice_client, discord.VoiceClient) and _is_busy(voice_client):
            source = voice_client.source
            if isinstance(source, PositionedAudio):
                return voice_client, source
        raise ControlError("Nothing is playing!")

    def _panel_state_for(self, guild_id: int, track: Track, *, paused: bool, position: float) -> PanelState:
        session = self.music_service.get_session(guild_id)
        return PanelState(
            paused=paused,
            position=position if self.music_service.supports_progress(track) else None,
            effects=session.effects if session else Effects(),
            effects_available=self.music_service.supports_effects(track),
        )

    def panel_state(self, guild: discord.Guild) -> PanelState:
        """Describe the guild's playback for the control panel.

        Raises:
            ControlError: Nothing is playing or paused.
        """
        voice_client, source = self._current(guild)
        return self._panel_state_for(guild.id, source.track, paused=voice_client.is_paused(), position=source.position)

    async def refresh_card(self, guild: discord.Guild) -> None:
        """Redraw the guild's "Now Playing" card after playback changed from somewhere else."""
        panel = self._panels.get(guild.id)
        if panel is None:
            return
        try:
            state = self.panel_state(guild)
        except ControlError:
            return  # the track ended meanwhile; the card is about to be retired
        await panel.refresh(state)

    def toggle_pause(self, guild: discord.Guild) -> None:
        """Pause the track in progress, or resume it if it is paused.

        A paused bot is not playing, so the inactivity timer runs while it is paused.

        Raises:
            ControlError: Nothing is playing or paused.
        """
        voice_client, _ = self._current(guild)
        self.music_service.update_activity(guild.id)
        if voice_client.is_paused():
            voice_client.resume()
        else:
            voice_client.pause()

    def skip_current(self, guild: discord.Guild) -> Track:
        """Stop the track in progress, which starts the next one.

        Returns:
            Track: The track that was skipped.

        Raises:
            ControlError: Nothing is playing or paused.
        """
        voice_client, source = self._current(guild)
        self.music_service.update_activity(guild.id)
        voice_client.stop()
        return source.track

    def change_effects(self, guild: discord.Guild, change: Callable[[Effects], Effects]) -> None:
        """Change the guild's effects and apply them to the track in progress.

        The track is not interrupted for the queue: a new FFmpeg is started at the
        current position with the new filters and swapped into the running player,
        so the player's ``after`` callback does not fire.

        Args:
            guild (discord.Guild): The guild whose playback to change.
            change (Callable[[Effects], Effects]): Maps the current effects to the new ones.

        Raises:
            ControlError: Nothing is playing, the track cannot take effects, effects
                were changed a moment ago, or FFmpeg could not be restarted.
        """
        voice_client, old_source = self._current(guild)
        session = self.music_service.get_session(guild.id)
        track = old_source.track
        if session is None:
            raise ControlError("Nothing is playing!")
        if not self.music_service.supports_effects(track):
            raise ControlError("Effects only work on YouTube tracks.")
        now = time.monotonic()
        if now < session.effects_locked_until:
            raise ControlError("Effects were changed a moment ago. Try again in a second.")

        effects = change(session.effects)
        self.music_service.update_activity(guild.id)
        position = old_source.position
        if track.duration is not None and position >= track.duration - _RESTART_MARGIN:
            # Too close to the end to be worth a restart; the next track starts with them.
            session.effects = effects
            return

        try:
            new_source = self._make_source(track, effects, start=position)
        except discord.ClientException as error:
            logger.exception("Could not restart %s with new effects", track.title, extra={"guild_id": guild.id})
            raise ControlError("Couldn't apply that effect.") from error
        session.effects = effects
        session.effects_locked_until = now + _EFFECT_COOLDOWN

        was_paused = voice_client.is_paused()
        voice_client.source = new_source  # discord.py resumes the player when its source is replaced
        if was_paused:
            voice_client.pause()
        self.client.loop.call_later(_REPLACED_SOURCE_GRACE, old_source.cleanup)
        if not _is_busy(voice_client):
            # The track ended while we were swapping; the player will never clean this one up.
            new_source.cleanup()

    @app_commands.command(name="skip", description="Skip the current song")
    @app_commands.guild_only()
    async def skip(self, interaction: discord.Interaction) -> None:
        """Skip the track in progress.

        Args:
            interaction (discord.Interaction): The Discord interaction.
        """
        if not interaction.guild or not interaction.guild_id:
            await interaction.response.send_message("This command can only be used in a server!")
            return

        self.music_service.update_activity(interaction.guild_id)
        if interaction.guild.voice_client:
            self.last_channel[interaction.guild_id] = interaction.channel
        try:
            self.skip_current(interaction.guild)
        except ControlError as error:
            await interaction.response.send_message(str(error))
            return
        await interaction.response.send_message("⏭️ Skipped!")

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
            await self._retire_panel(member.guild.id)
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
