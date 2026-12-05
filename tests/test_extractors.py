import pytest
from pydantic import ValidationError

from extractors.cdn_extractor import CdnExtractor
from extractors.errors import too_long_message
from extractors.extractor_factory import get_extractor
from extractors.soundcloud_extractor import SoundCloudExtractor
from extractors.ydl_options import build_ydl_options
from extractors.youtube_extractor import YouTubeExtractor, _rejection_message, _ydl_query
from schemas.audio_model import YtDLP
from utils.helper import PROJECT_ROOT


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("never gonna give you up", YouTubeExtractor),
        ("https://www.youtube.com/watch?v=abc", YouTubeExtractor),
        ("https://soundcloud.com/artist/track", SoundCloudExtractor),
        ("https://m.soundcloud.com/artist/track", SoundCloudExtractor),
        ("https://cdn.discordapp.com/attachments/1/2/song.mp3?ex=1", CdnExtractor),
        ("https://media.discordapp.net/attachments/1/2/song.mp3", CdnExtractor),
        # Links that only mention a trusted host must not be routed as that host.
        ("https://evil.example/?x=soundcloud.com", YouTubeExtractor),
        ("https://notsoundcloud.com/a/b", YouTubeExtractor),
        ("http://169.254.169.254/x#cdn.discordapp.com/attachments/a.mp3", YouTubeExtractor),
        ("file:///etc/passwd?cdn.discordapp.com/attachments/a.mp3", YouTubeExtractor),
        ("http://cdn.discordapp.com/attachments/1/2/song.mp3", YouTubeExtractor),
        ("https://cdn.discordapp.com/avatars/1/a.png", YouTubeExtractor),
    ],
)
def test_extractor_is_chosen_by_host(search: str, expected: type) -> None:
    assert isinstance(get_extractor(search), expected)


@pytest.mark.parametrize(
    ("search", "query"),
    [
        ("what is love?", "ytsearch1:what is love?"),
        ("https://youtu.be/abc", "https://youtu.be/abc"),
        ("https://www.youtube.com/watch?v=abc&list=PL1", "https://www.youtube.com/watch?v=abc&list=PL1"),
        ("https://music.youtube.com/watch?v=abc", "https://music.youtube.com/watch?v=abc"),
        # Other sites are searched for, never fetched.
        ("https://vimeo.com/123", "ytsearch1:https://vimeo.com/123"),
        ("https://youtube.com.evil.example/watch?v=abc", "ytsearch1:https://youtube.com.evil.example/watch?v=abc"),
    ],
)
def test_only_youtube_links_are_fetched_directly(search: str, query: str) -> None:
    assert _ydl_query(search) == query


def test_unknown_ydl_option_is_rejected() -> None:
    with pytest.raises(ValidationError):
        YtDLP(format="best", noplaylist=True, cookiefile="c.txt", nocheckcertificate=True)


def test_ydl_options_are_safe_defaults(config) -> None:
    opts = build_ydl_options(config)

    assert opts["cookiefile"] == str(PROJECT_ROOT / "cookies.txt")
    assert opts["playlist_items"] == "1"
    assert opts["noplaylist"] is True
    assert "nocheckcertificate" not in opts
    assert opts["extractor_args"]["youtube"]["player_client"]


def test_rejection_messages() -> None:
    assert "20:00" in too_long_message("Mix", 36_000, 1200)
    assert "10:00:00" in too_long_message("Mix", 36_000, 1200)
    assert "unknown length" in too_long_message("Mix", None, 1200)
    assert "live stream" in _rejection_message({"title": "Radio", "is_live": True}, 1200)
    assert "too long" in _rejection_message({"title": "Mix", "duration": 5000}, 1200)
