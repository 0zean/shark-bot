from enum import Enum

from pydantic import BaseModel


class TrackSource(Enum):
    """Where a track's audio lives, which decides how it is played and cleaned up."""

    DOWNLOAD = "download"  # local temp file owned by the track; deleted once it is no longer needed
    ATTACHMENT = "attachment"  # complete file served from Discord's CDN
    STREAM = "stream"  # remote stream URL (SoundCloud)


class Track(BaseModel):
    url: str
    title: str
    thumbnail_url: str | None
    duration: int | None
    source: TrackSource
    # Discord user who queued the track; set when it is queued, not by extractors.
    requester_id: int | None = None
