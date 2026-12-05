import asyncio
import json
import logging
import os
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import discord
from discord.channel import VocalGuildChannel

from schemas.audio_model import AudioConfig

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_SECONDS = 10


def load_config() -> AudioConfig:
    """Load bot audio configuration from the bundled JSON file.

    Returns:
        AudioConfig: A validated :class:`schemas.audio_model.AudioConfig` instance.
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(script_dir, "configs.json")

    with open(config_path, encoding="utf-8") as f:
        config = json.load(f)

    return AudioConfig(
        local_ffmpeg_options=config["ffmpeg"]["local"],
        stream_ffmpeg_options=config["ffmpeg"]["stream"],
        yt_dlp_options=config["ydl"],
        audio_types=tuple(config["audio_types"]),
        max_track_seconds=config["limits"]["max_track_seconds"],
        max_download_bytes=config["limits"]["max_download_bytes"],
    )


def get_file_extension(url: str) -> tuple[str, str]:
    """Extract the base filename and lowercased extension from a URL.

    Args:
        url (str): A fully-qualified URL string.

    Returns:
        tuple[str,str]: A ``(base_name, extension)`` tuple, e.g. ``("song", ".mp3")``.
    """
    parsed_url = urlparse(url)
    file_name = os.path.basename(parsed_url.path)
    base_name, file_extension = os.path.splitext(file_name)
    return base_name, file_extension.lower()


def convert_time(seconds: int | None) -> str:
    """Convert a duration in seconds to a human-readable ``hh:mm:ss`` string.

    Args:
        seconds (int|None): Duration in seconds, or ``None`` for uploaded files.

    Returns:
        str: A formatted time string such as ``"3:45"`` or ``"1:02:30"``.
        Returns ``"Upload"`` when *seconds* is ``None``.
    """
    if seconds is None:
        return "Upload"
    minute, sec = divmod(seconds, 60)
    hour, minute = divmod(minute, 60)
    if hour > 0:
        return f"{hour}:{minute:02d}:{sec:02d}"
    return f"{minute:02d}:{sec:02d}"


async def get_audio_duration(source: str) -> int | None:
    """Return the duration of an audio file in seconds, read from its container headers.

    Uses ``ffprobe`` so every format FFmpeg can play is supported and only the
    headers are fetched, never the whole file.

    Args:
        source (str): URL or local path of the audio file to inspect.

    Returns:
        int|None: Rounded duration in seconds, or ``None`` if it cannot be determined.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", source,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
    except OSError:
        logger.exception("Could not start ffprobe")
        return None

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=_PROBE_TIMEOUT_SECONDS)
    except TimeoutError:
        process.kill()
        await process.wait()
        logger.warning("ffprobe timed out", extra={"source": source})
        return None

    try:
        return round(float(stdout.decode().strip()))
    except ValueError:
        # Covers a non-zero exit (empty stdout) and containers that report "N/A".
        logger.warning("ffprobe could not read a duration: %s", stderr.decode(errors="replace").strip())
        return None


def get_user_voice_channel(interaction: discord.Interaction) -> VocalGuildChannel | None:
    """Return the voice channel the interaction user is currently in.

    Args:
        interaction (discord.Interaction): The Discord interaction.

    Returns:
        VocalGuildChannel|None: The user's :class:`discord.channel.VocalGuildChannel`, or ``None``.
    """
    if isinstance(interaction.user, discord.Member) and interaction.user.voice and interaction.user.voice.channel:
        return interaction.user.voice.channel
    return None


def clean_youtube_url(url: str) -> str:
    """Strip the ``list`` (playlist) query parameter from a YouTube URL.

    Args:
        url (str): A YouTube video URL, potentially containing playlist parameters.

    Returns:
        str: The cleaned URL with the ``list`` query parameter removed.
    """
    parsed = urlparse(url)
    query_params = parse_qs(parsed.query)
    query_params.pop("list", None)
    new_query = urlencode(query_params, doseq=True)
    return urlunparse(parsed._replace(query=new_query))
