import asyncio

import yt_dlp

from extractors.errors import TrackRejectedError, too_long_message
from extractors.ydl_options import build_ydl_options
from schemas.track import Track, TrackSource
from utils.config import BotConfig


class SoundCloudExtractor:
    """Extract a :class:`Track` that streams from a SoundCloud URL."""

    async def extract(self, search: str, config: BotConfig) -> Track | None:
        """
        Build a Track from a SoundCloud URL.

        Args:
            search (str): SoundCloud URL.
            config (ConfigInterface): Bot configuration (provides yt-dlp options and limits).

        Returns:
            Track|None: A :class:`Track` for the stream, or ``None`` if nothing was found.

        Raises:
            TrackRejectedError: The link is a set rather than a track, or the track is too long.
        """

        def _extract():
            with yt_dlp.YoutubeDL(build_ydl_options(config)) as ydl:
                return ydl.extract_info(search, download=False)  # type: ignore

        info = await asyncio.to_thread(_extract)
        if not info:
            return None
        if "entries" in info or "url" not in info:
            raise TrackRejectedError("I can only play single SoundCloud tracks, not sets or profiles.")

        duration = info.get("duration")
        if duration is not None and duration > config.MAX_TRACK_SECONDS:
            raise TrackRejectedError(too_long_message(info["title"], duration, config.MAX_TRACK_SECONDS))

        return Track(
            url=info["url"],
            title=info["title"],
            thumbnail_url=info.get("thumbnail"),
            duration=int(duration) if duration is not None else None,
            source=TrackSource.STREAM,
        )
