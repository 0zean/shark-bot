import shutil
import subprocess
from pathlib import Path

import pytest

from services.name_service import MAX_NICKNAME_LENGTH, NameService
from utils.helper import convert_time, get_audio_duration, get_file_extension

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg/ffprobe not installed"
)


@pytest.mark.parametrize(("seconds", "text"), [(None, "Upload"), (0, "00:00"), (225, "03:45"), (3750, "1:02:30")])
def test_convert_time(seconds: int | None, text: str) -> None:
    assert convert_time(seconds) == text


def test_get_file_extension_ignores_the_query_string() -> None:
    assert get_file_extension("https://cdn.discordapp.com/attachments/1/2/My.Song.MP3?ex=1&hm=2") == ("My.Song", ".mp3")


@pytest.fixture(params=["mp3", "m4a", "webm", "wav"])
def three_second_tone(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    audio = tmp_path / f"tone.{request.param}"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(audio)],
        check=True,
    )
    return audio


@needs_ffmpeg
async def test_duration_is_read_for_every_container(three_second_tone: Path) -> None:
    assert await get_audio_duration(str(three_second_tone)) == 3


@needs_ffmpeg
async def test_duration_of_unreadable_input_is_none(tmp_path: Path) -> None:
    junk = tmp_path / "junk.m4a"
    junk.write_text("not audio")

    assert await get_audio_duration(str(junk)) is None
    assert await get_audio_duration(str(tmp_path / "missing.mp3")) is None


def test_nicknames_always_fit_discords_limit() -> None:
    service = NameService()

    assert max(len(service.generate_random_nickname()) for _ in range(20_000)) <= MAX_NICKNAME_LENGTH


def test_nickname_is_truncated_when_nothing_fits() -> None:
    service = NameService()
    service.names, service.towns = ["A" * 30], ["B" * 30]

    assert len(service.generate_random_nickname()) <= MAX_NICKNAME_LENGTH
