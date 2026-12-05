from urllib.parse import urlparse

from extractors.cdn_extractor import CdnExtractor
from extractors.soundcloud_extractor import SoundCloudExtractor
from extractors.track_extractor import TrackExtractor
from extractors.youtube_extractor import YouTubeExtractor

_DISCORD_CDN_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})


def get_extractor(search: str) -> TrackExtractor:
    """Return the appropriate :class:`TrackExtractor` for the given search string.

    Routing is by the URL's host, never by a substring, so a link to some other
    site cannot pose as SoundCloud or as a Discord attachment. Anything that is
    not a recognised link goes to YouTube, which treats it as a search.

    Args:
        search (str): A search query or URL string.

    Returns:
        TrackExtractor: A :class:`extractors.track_extractor.TrackExtractor` instance.
    """
    url = urlparse(search.strip())
    host = (url.hostname or "").lower()
    if url.scheme in ("http", "https"):
        if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
            return SoundCloudExtractor()
        if url.scheme == "https" and host in _DISCORD_CDN_HOSTS and url.path.startswith("/attachments/"):
            return CdnExtractor()
    return YouTubeExtractor()
