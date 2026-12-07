import discord

from schemas.track import Track

# discord.py's FFmpegOpusAudio yields one 20 ms Opus packet per read().
_FRAME_SECONDS = 0.02


class PositionedAudio(discord.FFmpegOpusAudio):
    """An FFmpeg audio source that knows which track it plays and how far into it playback is.

    The position is what lets a running track be restarted at the same point
    with different filters.
    """

    def __init__(
        self,
        track: Track,
        *,
        start: float = 0.0,
        speed: float = 1.0,
        before_options: str | None = None,
        options: str | None = None,
    ) -> None:
        """Start FFmpeg on ``track``.

        Args:
            track (Track): The track to play.
            start (float): Seconds into the track that FFmpeg was told to start at.
            speed (float): Tempo multiplier applied by the filters: track seconds consumed per second heard.
            before_options (str | None): FFmpeg arguments placed before the input.
            options (str | None): FFmpeg arguments placed after the input.
        """
        super().__init__(track.url, before_options=before_options, options=options)
        self.track = track
        self._start = start
        self._speed = speed
        self._frames_read = 0

    def read(self) -> bytes:
        data = super().read()
        if data:
            self._frames_read += 1
        return data

    @property
    def position(self) -> float:
        """Seconds into the track that have been played."""
        return self._start + self._frames_read * _FRAME_SECONDS * self._speed
