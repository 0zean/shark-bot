import hashlib
import logging
from collections.abc import Mapping

import discord

from utils.helper import PROJECT_ROOT

logger = logging.getLogger(__name__)

# PNGs drawn by scripts/build_icons.py; the file name (without .png) is the icon's name.
ICON_DIR = PROJECT_ROOT / "utils" / "icons"
# Application emoji owned by this module are named "<prefix><icon>_<hash of the image>".
_PREFIX = "shark_"

# Standard emoji used when the custom ones are unavailable, so the controls always work.
_FALLBACK = {
    "pause": "⏸️",
    "play": "▶️",
    "skip": "⏭️",
    "effects": "✨",
    "minus": "🔽",
    "plus": "🔼",
    "reset": "🔄",
    "close": "✖️",
}
_PROGRESS_SEGMENTS = 12


class Icons:
    """The emoji the player's buttons and progress bar are drawn with."""

    def __init__(self, custom: Mapping[str, discord.PartialEmoji] | None = None) -> None:
        """Create the icon set.

        Args:
            custom (Mapping[str, discord.PartialEmoji] | None): Uploaded application emoji by
                icon name. Any icon missing from it falls back to a standard emoji.
        """
        self._custom = dict(custom or {})

    def __getitem__(self, name: str) -> discord.PartialEmoji:
        """Return the emoji for a button icon such as ``"pause"``."""
        return self._custom.get(name) or discord.PartialEmoji(name=_FALLBACK[name])

    def progress_bar(self, fraction: float) -> str:
        """Return message text that draws a progress bar.

        Args:
            fraction (float): How much of the bar is filled, from 0 to 1.
        """
        filled = round(min(max(fraction, 0.0), 1.0) * _PROGRESS_SEGMENTS)
        states = ["on" if index < filled else "off" for index in range(_PROGRESS_SEGMENTS)]
        pieces = ["left", *["mid"] * (_PROGRESS_SEGMENTS - 2), "right"]
        names = [f"bar_{piece}_{state}" for piece, state in zip(pieces, states, strict=True)]
        if all(name in self._custom for name in names):
            return "".join(str(self._custom[name]) for name in names)
        return "".join("▰" if state == "on" else "▱" for state in states)


async def sync_icons(client: discord.Client) -> Icons:
    """Make the application's emoji match the PNGs in ``ICON_DIR`` and return them.

    Each emoji's name carries a hash of its image, so an icon that was redrawn is
    uploaded again and its old version deleted. Only emoji with this module's
    prefix are touched. If Discord refuses, the bot runs with standard emoji.

    Args:
        client (discord.Client): The logged-in bot.
    """
    wanted = {}
    for path in sorted(ICON_DIR.glob("*.png")):
        image = path.read_bytes()
        wanted[f"{_PREFIX}{path.stem}_{hashlib.sha1(image).hexdigest()[:6]}"] = (path.stem, image)

    custom: dict[str, discord.PartialEmoji] = {}
    try:
        existing = {emoji.name: emoji for emoji in await client.fetch_application_emojis()}
        for emoji_name, (icon, image) in wanted.items():
            emoji = existing.get(emoji_name) or await client.create_application_emoji(name=emoji_name, image=image)
            custom[icon] = discord.PartialEmoji(name=emoji.name, id=emoji.id)
        for emoji_name, emoji in existing.items():
            if emoji_name.startswith(_PREFIX) and emoji_name not in wanted:
                await emoji.delete()
    except discord.HTTPException:
        logger.exception("Could not set up the custom button icons; using standard emoji for the missing ones")
    return Icons(custom)
