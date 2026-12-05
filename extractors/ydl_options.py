import logging
from typing import Any

from utils.config import BotConfig
from utils.helper import PROJECT_ROOT

# yt-dlp reports through this logger instead of printing to stdout.
_ydl_logger = logging.getLogger("yt_dlp")


def build_ydl_options(config: BotConfig) -> dict[str, Any]:
    """Return the yt-dlp options every extractor starts from.

    Args:
        config (BotConfig): Bot configuration (provides the configured yt-dlp options).

    Returns:
        dict[str, Any]: A fresh options dict the caller may add to.
    """
    opts: dict[str, Any] = config.YDL_OPTIONS.model_dump(exclude_none=True)
    # Resolved against the project, not the working directory the bot was started from.
    opts["cookiefile"] = str(PROJECT_ROOT / opts["cookiefile"])
    # A link to a playlist or set must never fetch more than its first entry.
    opts["playlist_items"] = "1"
    opts["logger"] = _ydl_logger
    return opts
