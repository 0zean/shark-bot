import asyncio
import logging
import os
import tempfile
import uuid
from typing import Any
from urllib.parse import urlparse

import yt_dlp
from yt_dlp.utils import match_filter_func

from extractors.errors import TrackRejectedError, too_long_message
from extractors.ydl_options import build_ydl_options
from schemas.track import Track, TrackSource
from utils.config import BotConfig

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


_YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"})


def _ydl_query(search: str) -> str:
    """Turn user input into what yt-dlp should fetch.

    A YouTube link is fetched as given. Everything else, including links to other
    sites, becomes a YouTube search, so the bot never fetches an arbitrary URL.
    """
    url = urlparse(search.strip())
    if url.scheme in ("http", "https") and (url.hostname or "").lower() in _YOUTUBE_HOSTS:
        return search.strip()
    return f"ytsearch1:{search}"


def _rejection_message(info: dict[str, Any], max_seconds: int) -> str:
    """Explain to the user why a found video was not downloaded."""
    title = info.get("title") or "That video"
    if info.get("is_live"):
        return f"**{title}** is a live stream, which I can't play."
    return too_long_message(title, info.get("duration"), max_seconds)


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
            opts = build_ydl_options(config)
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
                info = ydl.extract_info(_ydl_query(search), download=True)
                if rejected:
                    raise TrackRejectedError(_rejection_message(rejected[0], max_seconds))
                if not info:
                    return None
                # A search or playlist link wraps its videos in "entries"; a video link is the video itself.
                entries = info.get("entries")
                entry = info if entries is None else next(iter(entries), None)
                if not entry:
                    return None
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
