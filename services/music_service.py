import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from extractors.errors import TrackRejectedError
from extractors.extractor_factory import get_extractor
from schemas.effects import Effects
from schemas.track import Track, TrackSource
from utils.config import BotConfig
from utils.helper import get_audio_duration

logger = logging.getLogger(__name__)


@dataclass
class GuildSession:
    """Everything the bot remembers about one guild while it is in a voice channel.

    A session exists from the moment the bot joins voice until it leaves. Closing
    the session is the whole of state cleanup, so nothing can outlive a disconnect.
    """

    queue: list[Track] = field(default_factory=list)
    # Last time something happened: a command, a user joining, or audio playing.
    last_activity: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Chosen by the listeners; kept from track to track until the bot leaves.
    effects: Effects = field(default_factory=Effects)
    # time.monotonic() before which effects may not change again (each change restarts FFmpeg).
    effects_locked_until: float = 0.0


class MusicService:
    """Business logic layer for music playback.

    Manages per-guild sessions (queue, activity and effects) and track extraction.
    Does not depend on Discord primitives.
    """

    def __init__(self, config: BotConfig) -> None:
        self.config = config
        self._sessions: dict[int, GuildSession] = {}

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------

    def open_session(self, guild_id: int) -> GuildSession:
        """Return the guild's session, creating it if the bot has just joined voice.

        Args:
            guild_id (int): The Discord guild ID.

        Returns:
            GuildSession: The live session for the guild.
        """
        return self._sessions.setdefault(guild_id, GuildSession())

    def get_session(self, guild_id: int) -> GuildSession | None:
        """Return the guild's session, or ``None`` if the bot is not in voice there.

        Args:
            guild_id (int): The Discord guild ID.
        """
        return self._sessions.get(guild_id)

    def close_session(self, guild_id: int) -> None:
        """Forget everything about a guild and delete its queued downloads.

        Safe to call when no session exists.

        Args:
            guild_id (int): The Discord guild ID.
        """
        session = self._sessions.pop(guild_id, None)
        if session is None:
            return
        for track in session.queue:
            self.discard_track(track)

    # ------------------------------------------------------------------
    # Queue management
    # ------------------------------------------------------------------

    def add_to_queue(self, guild_id: int, track: Track) -> None:
        """Append a track to the guild's queue.

        Args:
            guild_id (int): The Discord guild ID.
            track (Track): The track to add.
        """
        self.open_session(guild_id).queue.append(track)

    def next_track(self, guild_id: int) -> Track | None:
        """Remove and return the next queued track.

        Args:
            guild_id (int): The Discord guild ID.

        Returns:
            Track|None: The next track, or ``None`` if the queue is empty or there is no session.
        """
        session = self._sessions.get(guild_id)
        if session is None or not session.queue:
            return None
        return session.queue.pop(0)

    def discard_track(self, track: Track) -> None:
        """Release whatever a track holds once it will not be played (again).

        Only downloaded tracks own a file; attachments and streams hold nothing.
        Safe to call more than once and from the audio player thread.

        Args:
            track (Track): The track that finished, failed, or was dropped from a queue.
        """
        if track.source is not TrackSource.DOWNLOAD:
            return
        try:
            Path(track.url).unlink(missing_ok=True)
        except OSError:
            logger.warning("Failed to remove downloaded file: %s", track.url)

    # ------------------------------------------------------------------
    # Activity tracking
    # ------------------------------------------------------------------

    def update_activity(self, guild_id: int) -> None:
        """Record the current UTC time as the latest activity for a guild's session.

        Does nothing when the bot has no session in the guild.

        Args:
            guild_id (int): The Discord guild ID.
        """
        session = self._sessions.get(guild_id)
        if session is not None:
            session.last_activity = datetime.now(UTC)

    def get_inactive_guilds(self) -> list[int]:
        """Return guild IDs whose session has had no activity for the inactivity threshold.

        Playback counts as activity only because the caller records it (see
        ``MusicBot.check_inactivity``); this method knows nothing about audio.

        Returns:
            list[int]: A list of guild IDs that should be disconnected.
        """
        now = datetime.now(UTC)
        return [
            guild_id
            for guild_id, session in self._sessions.items()
            if (now - session.last_activity).total_seconds() > self.config.INACTIVITY_TIMER
        ]

    # ------------------------------------------------------------------
    # File validation & track extraction
    # ------------------------------------------------------------------

    def validate_file(self, file_name: str, file_size: int) -> tuple[bool, str | None]:
        """Validate an uploaded audio file against configured limits.

        Args:
            file_name (str): The original filename of the attachment.
            file_size (int): The file size in bytes.

        Returns:
            tuple[bool,str|None]: A ``(valid, error_message)`` tuple. ``error_message`` is ``None``
            when the file is valid.
        """
        if not file_name.lower().endswith(self.config.AUDIO_TYPES):
            return False, f"Invalid file type! supported formats: `{', '.join(self.config.AUDIO_TYPES)}`"
        if file_size > self.config.MAX_FILE_SIZE:
            limit_mb = self.config.MAX_FILE_SIZE / 1_048_576
            return False, f"File is larger than {limit_mb:g} MB: `{file_size / 1_048_576:.2f} MB`"
        return True, None

    async def extract_track_info(
        self, search: str | None, file_url: str | None, file_name: str | None
    ) -> tuple[Track | None, str | None]:
        """Extract track metadata from a search string or a Discord CDN URL.

        Args:
            search (str|None): A search query or direct URL.
            file_url (str|None): CDN URL of an uploaded audio file.
            file_name (str|None): Original filename of the uploaded audio file.

        Returns:
            tuple[Track|None,str|None]: A ``(track, error_message)`` tuple. On success ``error_message`` is
            ``None``; on failure ``track`` is ``None``.
        """
        if file_url and file_name:
            duration = await get_audio_duration(file_url)
            upload = Track(
                url=file_url,
                title=file_name,
                thumbnail_url=None,
                duration=duration,
                source=TrackSource.ATTACHMENT,
            )
            return upload, None

        if not search:
            return None, "You need to provide a search query or a file!"

        try:
            extractor = get_extractor(search=search)
            track = await extractor.extract(search=search, config=self.config)
            if track is None:
                return None, f"Nothing found for: `{search}`"
            return track, None
        except TrackRejectedError as e:
            return None, str(e)
        except Exception:
            logger.exception("Error extracting track info", extra={"search": search})
            return None, f"An error occurred while searching for: `{search}`"

    # ------------------------------------------------------------------
    # Effects & FFmpeg options
    # ------------------------------------------------------------------

    def supports_effects(self, track: Track) -> bool:
        """Whether effects can be applied to a track.

        Changing an effect restarts FFmpeg at the current position. Only a local
        file can be reopened at an exact position instantly, so only downloads qualify.

        Args:
            track (Track): The track in question.
        """
        return track.source is TrackSource.DOWNLOAD

    def supports_progress(self, track: Track) -> bool:
        """Whether a track's progress can be shown: its length must be known, and it must not be a remote stream.

        Args:
            track (Track): The track in question.
        """
        return track.duration is not None and track.source is not TrackSource.STREAM

    def effects_for(self, guild_id: int, track: Track) -> Effects:
        """Return the effects ``track`` should be played with in a guild.

        Args:
            guild_id (int): The Discord guild ID.
            track (Track): The track about to be played.

        Returns:
            Effects: The guild's chosen effects, or none if the track does not support them.
        """
        session = self._sessions.get(guild_id)
        if session is None or not self.supports_effects(track):
            return Effects()
        return session.effects

    def get_ffmpeg_options(self, track: Track, effects: Effects | None = None, start: float = 0.0) -> dict[str, str]:
        """Return the FFmpeg options for a track, chosen by how its audio is read.

        Args:
            track (Track): The track about to be played.
            effects (Effects | None): Effects to apply as an audio filter chain.
            start (float): Seconds into the track to start at.

        Returns:
            dict[str,str]: ``before_options`` / ``options`` for an FFmpeg audio source.
        """
        # Attachments and streams are both read over HTTP.
        base = (
            self.config.FILE_FFMPEG_OPTIONS if track.source is TrackSource.DOWNLOAD else self.config.HTTP_FFMPEG_OPTIONS
        )
        options = dict(base)
        if start > 0:
            # Before the input, so FFmpeg seeks rather than decoding and discarding.
            options["before_options"] = f"{base.get('before_options', '')} -ss {start:.3f}".strip()
        chain = effects.filter_chain() if effects else None
        if chain:
            options["options"] = f'{base.get("options", "")} -af "{chain}"'.strip()
        return options
