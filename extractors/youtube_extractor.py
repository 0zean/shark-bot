import asyncio
import logging
import os
import tempfile
import uuid
from typing import Any

import yt_dlp
from yt_dlp.utils import match_filter_func

from extractors.errors import TrackRejectedError
from schemas.track import Track, TrackSource
from utils.config import BotConfig
from utils.helper import clean_youtube_url, convert_time

logger = logging.getLogger(__name__)

DOWNLOAD_DIR = os.path.join(tempfile.gettempdir(), "shark_bot_audio")


def reset_download_dir() -> None:
    """Create the download directory and remove files left behind by a previous run."""
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    for entry in os.scandir(DOWNLOAD_DIR):
        if entry.is_file():
            try:
                os.remove(entry.path)
            except OSError:
                logger.warning("Failed to remove leftover download: %s", entry.path)


def _rejection_message(info: dict[str, Any], max_seconds: int) -> str:
    """Explain to the user why a found video was not downloaded."""
    title = info.get("title") or "That video"
    if info.get("is_live"):
        return f"**{title}** is a live stream, which I can't play."
    duration = info.get("duration")
    length = convert_time(int(duration)) if duration is not None else "unknown length"
    return f"**{title}** is too long (`{length}`). The limit is `{convert_time(max_seconds)}`."


class YouTubeExtractor:
    """Extract a :class:`Track` from a YouTube URL by downloading the audio locally."""

    async def extract(self, search: str, config: BotConfig) -> Track | None:
        """
        Download audio from a YouTube URL and build a Track pointing to the local file.

        Args:
            search (str): YouTube URL or search query.
            config (ConfigInterface): Bot configuration (provides yt-dlp options and limits).

        Returns:
            Track|None: A :class:`Track` pointing to the downloaded file,
            or ``None`` if nothing was found.

        Raises:
            TrackRejectedError: The track is live, too long, or too large to download.
        """
        max_seconds = config.MAX_TRACK_SECONDS
        max_bytes = config.MAX_DOWNLOAD_BYTES

        def _extract() -> Track | None:
            os.makedirs(DOWNLOAD_DIR, exist_ok=True)
            opts: dict[str, Any] = config.YDL_OPTIONS.model_dump()
            # A unique name per request: the same video queued twice (or in two guilds)
            # must not share a file, because each track deletes its own when done.
            opts["outtmpl"] = os.path.join(DOWNLOAD_DIR, f"%(id)s-{uuid.uuid4().hex}.%(ext)s")
            # The filter stops yt-dlp before it downloads and drops the entry from the
            # result, so remember what was rejected to tell the user why.
            passes_limits = match_filter_func(f"!is_live & duration <= {max_seconds}")
            rejected: list[dict[str, Any]] = []

            def within_limits(info: dict[str, Any], *, incomplete: bool = False) -> str | None:
                reason: str | None = passes_limits(info, incomplete=incomplete)
                if reason is not None:
                    rejected.append(info)
                return reason

            opts["match_filter"] = within_limits
            opts["max_filesize"] = max_bytes

            with yt_dlp.YoutubeDL(opts) as ydl:
                cleaned_search = clean_youtube_url(url=search)
                info = ydl.extract_info(f"ytsearch:{cleaned_search}", download=True)
                if rejected:
                    raise TrackRejectedError(_rejection_message(rejected[0], max_seconds))
                if not info or not info.get("entries"):
                    return None
                entry = info["entries"][0]
                title = str(entry["title"])

                filepath = ydl.prepare_filename(entry)
                if not os.path.isfile(filepath):
                    # yt-dlp skips the download without raising when max_filesize is exceeded.
                    raise TrackRejectedError(
                        f"**{title}** could not be downloaded (limit `{max_bytes // 1_000_000} MB`)."
                    )

                return Track(
                    url=filepath,
                    title=title,
                    thumbnail_url=f"https://img.youtube.com/vi/{entry['id']}/default.jpg",
                    duration=int(entry["duration"]),
                    source=TrackSource.DOWNLOAD,
                )

        return await asyncio.to_thread(_extract)
