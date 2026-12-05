from utils.helper import convert_time


class TrackRejectedError(Exception):
    """A track was found but will not be played. The message is safe to show to the user."""


def too_long_message(title: str, duration: float | None, max_seconds: int) -> str:
    """Explain that a track exceeds the configured length limit.

    Args:
        title (str): The track title.
        duration (float | None): The track's duration in seconds, if known.
        max_seconds (int): The configured limit.
    """
    length = convert_time(int(duration)) if duration is not None else "unknown length"
    return f"**{title}** is too long (`{length}`). The limit is `{convert_time(max_seconds)}`."
