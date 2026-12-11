"""Shared fixtures and stand-ins for the Discord objects the cogs touch."""

import asyncio
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from schemas.track import Track, TrackSource
from services.music_service import MusicService
from utils.config import BotConfig
from utils.helper import load_config


@pytest.fixture
def config() -> BotConfig:
    return BotConfig(load_config())


@pytest.fixture
def service(config: BotConfig) -> MusicService:
    return MusicService(config)


@pytest.fixture
def make_track(tmp_path: Path) -> Callable[..., Track]:
    """Build tracks; DOWNLOAD tracks get a real (empty) file so cleanup can be observed."""
    counter = iter(range(1000))

    def _make(title: str = "song", source: TrackSource = TrackSource.DOWNLOAD, duration: int | None = 60) -> Track:
        if source is TrackSource.DOWNLOAD:
            path = tmp_path / f"{next(counter)}-{title}.webm"
            path.touch()
            url = str(path)
        else:
            url = f"https://example.invalid/{title}"
        return Track(url=url, title=title, thumbnail_url=None, duration=duration, source=source)

    return _make


class FakeTextChannel:
    """Records what the bot posts to the music text channel."""

    mention = "#music"

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.messages: list[FakeMessage] = []

    async def send(
        self, content: str | None = None, *, embed: discord.Embed | None = None, view: object = None
    ) -> "FakeMessage":
        shown = embed or (view if content is None else None)  # a Now Playing card carries its own text
        self.sent.append(f"{shown.title}: {shown.description}" if shown else str(content))
        self.messages.append(FakeMessage(self, view))
        return self.messages[-1]

    def get_partial_message(self, message_id: int) -> "FakeMessage":
        return next(m for m in self.messages if m.id == message_id)


class FakeMessage:
    """A sent message; ``view`` is the buttons currently attached to it."""

    _ids = iter(range(1, 1_000_000))

    def __init__(self, channel: object, view: object = None) -> None:
        self.id = next(FakeMessage._ids)
        self.channel = channel
        self.view = view

    async def edit(self, *, view: object = None) -> None:
        self.view = view
        self.edits = getattr(self, "edits", 0) + 1


class FakeVoiceClient(discord.VoiceClient):
    """A voice client whose player is driven by the test instead of a thread."""

    def __init__(self, guild: "FakeGuild", channel: "FakeVoiceChannel") -> None:
        self._guild, self._channel = guild, channel
        self.connected = True
        self.paused = False
        self.current: object | None = None
        self.after: Callable[[Exception | None], None] | None = None
        self.started: list[str] = []
        self.on_disconnect: Callable[[], object] | None = None

    guild = property(lambda self: self._guild)
    channel = property(lambda self: self._channel)

    def is_connected(self) -> bool:
        return self.connected

    def is_playing(self) -> bool:
        return self.current is not None and not self.paused

    def is_paused(self) -> bool:
        return self.current is not None and self.paused

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    @property
    def source(self):
        return self.current

    @source.setter
    def source(self, value) -> None:
        # Like discord.py: replacing the source resumes the player.
        self.current, self.paused = value, False

    def play(self, source, *, after=None, **_: object) -> None:
        if self.current is not None:
            raise discord.ClientException("Already playing audio.")
        self.current, self.after = source, after
        self.started.append(os.path.basename(source.url))

    def stop(self) -> None:
        self.current, self.paused = None, False

    async def disconnect(self, *, force: bool = False) -> None:
        # Like discord.py: the player stops and its `after` callback's work runs
        # while the disconnect is still in progress.
        self.current = None
        if self.on_disconnect is not None:
            await self.on_disconnect()
        self.connected = False
        self._guild.voice_client = None

    async def finish_track(self) -> None:
        """Simulate the current track ending: the player goes idle, then calls `after` off-loop."""
        after, self.current, self.paused = self.after, None, False
        assert after is not None
        await asyncio.get_running_loop().run_in_executor(None, after, None)
        await asyncio.sleep(0.05)  # let the scheduled advance run


class FakeVoiceChannel:
    def __init__(self, guild: "FakeGuild", name: str = "General", connect_error: Exception | None = None) -> None:
        self.guild, self.name, self.connect_error = guild, name, connect_error
        self.connect_kwargs: list[dict[str, object]] = []
        self.members: list[object] = []

    @property
    def mention(self) -> str:
        return f"#{self.name}"

    async def connect(self, **kwargs: object) -> FakeVoiceClient:
        self.connect_kwargs.append(kwargs)
        if self.connect_error is not None:
            raise self.connect_error
        self.guild.voice_client = FakeVoiceClient(self.guild, self)
        return self.guild.voice_client


class FakeGuild:
    def __init__(self, guild_id: int = 1) -> None:
        self.id = guild_id
        self.name = f"guild-{guild_id}"
        self.voice_client: FakeVoiceClient | None = None
        self.member_colors: dict[int, discord.Color] = {}

    def get_member(self, user_id: int) -> SimpleNamespace | None:
        color = self.member_colors.get(user_id)
        return SimpleNamespace(color=color) if color else None


def make_member(user_id: int = 42, voice_channel: FakeVoiceChannel | None = None) -> discord.Member:
    """A real ``discord.Member`` subclass instance, so ``isinstance`` checks in the cogs pass."""

    class _Member(discord.Member):
        id = user_id
        display_name = "Ann"
        voice = SimpleNamespace(channel=voice_channel) if voice_channel else None

        def __init__(self) -> None:
            pass

    return _Member()


class FakeFollowup:
    def __init__(self, channel: object = None) -> None:
        self.sent: list[tuple[str, bool]] = []
        self.channel = channel

    async def send(
        self,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: object = None,
        ephemeral: bool = False,
        wait: bool = True,
    ):
        shown = embed or (view if content is None else None)
        self.sent.append((str(shown.title) if shown else str(content), ephemeral))
        message = FakeMessage(self.channel, view)
        if isinstance(self.channel, FakeTextChannel):
            self.channel.messages.append(message)
        return message

    @property
    def texts(self) -> list[str]:
        return [text for text, _ in self.sent]


class FakeResponse:
    def __init__(self) -> None:
        self.deferred_ephemeral: bool | None = None
        self.sent: list[str] = []
        self.ephemeral: list[bool] = []
        self.edited_views: list[object] = []
        self.sent_views: list[object] = []
        self.deferred = False

    async def defer(self, *, ephemeral: bool = False) -> None:
        self.deferred_ephemeral = ephemeral
        self.deferred = True

    async def send_message(self, content: str | None = None, *, view: object = None, ephemeral: bool = False) -> None:
        if view is not None:
            self.sent_views.append(view)
        else:
            self.sent.append(str(content))
        self.ephemeral.append(ephemeral)

    async def edit_message(self, *, view: object = None) -> None:
        self.edited_views.append(view)

    def is_done(self) -> bool:
        return self.deferred_ephemeral is not None


def make_interaction(guild: FakeGuild | None, user: object, channel: object = None) -> SimpleNamespace:
    return SimpleNamespace(
        guild=guild,
        guild_id=guild.id if guild else None,
        user=user,
        channel=channel,
        followup=FakeFollowup(channel),
        response=FakeResponse(),
        command=SimpleNamespace(name="test"),
        data=None,
    )
