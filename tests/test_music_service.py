from datetime import timedelta
from pathlib import Path

import pytest

from extractors.errors import TrackRejectedError
from schemas.effects import Effects
from schemas.track import Track, TrackSource
from services import music_service
from services.music_service import MusicService


def test_track_requires_a_source() -> None:
    with pytest.raises(ValueError):
        Track(url="x", title="t", thumbnail_url=None, duration=1)


def test_queue_is_first_in_first_out(service: MusicService, make_track) -> None:
    first, second = make_track("a"), make_track("b")
    service.add_to_queue(1, first)
    service.add_to_queue(1, second)

    assert service.next_track(1) is first
    assert service.next_track(1) is second
    assert service.next_track(1) is None


def test_next_track_without_a_session_is_none(service: MusicService) -> None:
    assert service.next_track(99) is None
    assert service.get_session(99) is None


def test_closing_a_session_deletes_queued_downloads_only(service: MusicService, make_track) -> None:
    download = make_track("dl")
    attachment = make_track("att", source=TrackSource.ATTACHMENT)
    service.add_to_queue(1, download)
    service.add_to_queue(1, attachment)

    service.close_session(1)

    assert service.get_session(1) is None
    assert not Path(download.url).exists()


def test_closing_twice_and_discarding_twice_are_harmless(service: MusicService, make_track) -> None:
    track = make_track()
    service.add_to_queue(1, track)
    service.close_session(1)
    service.close_session(1)
    service.discard_track(track)


def test_activity_on_a_closed_guild_does_not_reopen_it(service: MusicService) -> None:
    service.update_activity(1)
    assert service.get_session(1) is None
    assert service.get_inactive_guilds() == []


def test_only_sessions_past_the_timer_are_inactive(service: MusicService, config) -> None:
    stale = service.open_session(1)
    service.open_session(2)
    stale.last_activity -= timedelta(seconds=config.INACTIVITY_TIMER + 1)

    assert service.get_inactive_guilds() == [1]

    service.update_activity(1)
    assert service.get_inactive_guilds() == []


def test_ffmpeg_options_follow_how_the_audio_is_read(service: MusicService, config, make_track) -> None:
    assert service.get_ffmpeg_options(make_track(source=TrackSource.DOWNLOAD)) == config.FILE_FFMPEG_OPTIONS
    assert service.get_ffmpeg_options(make_track(source=TrackSource.ATTACHMENT)) == config.HTTP_FFMPEG_OPTIONS
    assert service.get_ffmpeg_options(make_track(source=TrackSource.STREAM)) == config.HTTP_FFMPEG_OPTIONS
    # Network flags make FFmpeg exit when the input is a file.
    assert "reconnect" not in config.FILE_FFMPEG_OPTIONS.get("before_options", "")


def test_ffmpeg_options_add_a_seek_and_filters_without_touching_the_config(service, config, make_track) -> None:
    track = make_track(source=TrackSource.STREAM)
    before = dict(config.HTTP_FFMPEG_OPTIONS)

    options = service.get_ffmpeg_options(track, Effects(speed=1.25), start=12.5)

    assert options["before_options"] == f"{before['before_options']} -ss 12.500"
    assert options["options"] == '-vn -af "rubberband=tempo=1.25:pitch=1.00000"'
    assert config.HTTP_FFMPEG_OPTIONS == before


def test_effects_apply_only_to_downloads_and_only_inside_a_session(service, make_track) -> None:
    download, stream = make_track(source=TrackSource.DOWNLOAD), make_track(source=TrackSource.STREAM)
    assert service.effects_for(1, download) == Effects()  # no session

    service.open_session(1).effects = Effects(bass_db=6)

    assert service.effects_for(1, download) == Effects(bass_db=6)
    assert service.effects_for(1, stream) == Effects()


@pytest.mark.parametrize(
    ("name", "size", "valid"),
    [("a.mp3", 1_000, True), ("A.M4A", 1_000, True), ("a.txt", 1_000, False), ("a.mp3", 50_000_000, False)],
)
def test_validate_file(service: MusicService, name: str, size: int, valid: bool) -> None:
    ok, message = service.validate_file(name, size)
    assert ok is valid
    assert (message is None) is valid


class _StubExtractor:
    def __init__(self, result: Track | None = None, error: Exception | None = None) -> None:
        self.result, self.error = result, error

    async def extract(self, search: str, config) -> Track | None:
        if self.error:
            raise self.error
        return self.result


async def test_extract_requires_a_search_or_a_file(service: MusicService) -> None:
    track, message = await service.extract_track_info(None, None, None)
    assert track is None
    assert message == "You need to provide a search query or a file!"


@pytest.mark.parametrize(
    ("extractor", "expected"),
    [
        (_StubExtractor(result=None), "Nothing found for: `q`"),
        (_StubExtractor(error=TrackRejectedError("too long")), "too long"),
        (_StubExtractor(error=RuntimeError("secret detail")), "An error occurred while searching for: `q`"),
    ],
)
async def test_extract_failures_become_user_messages(service: MusicService, monkeypatch, extractor, expected) -> None:
    monkeypatch.setattr(music_service, "get_extractor", lambda search: extractor)

    track, message = await service.extract_track_info("q", None, None)

    assert track is None
    assert message == expected


async def test_uploads_become_attachment_tracks(service: MusicService, monkeypatch) -> None:
    async def fake_duration(url: str) -> int:
        return 12

    monkeypatch.setattr(music_service, "get_audio_duration", fake_duration)

    track, message = await service.extract_track_info(None, "https://cdn.discordapp.com/attachments/1/2/a.m4a", "a.m4a")

    assert message is None
    assert track is not None
    assert (track.source, track.duration, track.title) == (TrackSource.ATTACHMENT, 12, "a.m4a")
