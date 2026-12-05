"""Behaviour of the music cog, driven through fake Discord objects (see conftest)."""

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import discord
import pytest

from cogs import music_cog
from cogs.music_cog import MusicBot
from schemas.track import Track
from services.music_service import MusicService
from tests.conftest import FakeGuild, FakeTextChannel, FakeVoiceChannel, FakeVoiceClient, make_interaction, make_member

BOT_ID = 999


class FakeSource:
    """Stands in for discord.FFmpegOpusAudio; fails to start for titles listed in ``broken``."""

    broken: ClassVar[set[str]] = set()

    def __init__(self, url: str, **_: object) -> None:
        if any(name in url for name in FakeSource.broken):
            raise discord.ClientException("ffmpeg was not found.")
        self.url = url

    def cleanup(self) -> None:
        pass


class World:
    """One guild with a voice channel, a text channel, and a cog wired to them."""

    def __init__(self, cog: MusicBot, service: MusicService, client: SimpleNamespace) -> None:
        self.cog, self.service, self.client = cog, service, client
        self.guild = FakeGuild(1)
        self.voice = FakeVoiceChannel(self.guild, "General")
        self.other_voice = FakeVoiceChannel(self.guild, "Other")
        self.text = FakeTextChannel()
        self.results: dict[str, Track] = {}
        client.guilds[self.guild.id] = self.guild

    @property
    def vc(self) -> FakeVoiceClient:
        assert self.guild.voice_client is not None
        return self.guild.voice_client

    async def play(self, search: str | None = None, *, user_id: int = 42, channel: FakeVoiceChannel | None = None):
        voice = self.voice if channel is None else channel
        interaction = make_interaction(self.guild, make_member(user_id, voice), self.text)
        await self.cog.play.callback(self.cog, interaction, search=search)
        return interaction.followup.texts

    def started_titles(self) -> list[str]:
        return [name.split("-", 1)[1].removesuffix(".webm") for name in self.vc.started]


@pytest.fixture
async def world(service: MusicService, make_track, monkeypatch):
    monkeypatch.setattr(music_cog.discord, "FFmpegOpusAudio", FakeSource)
    FakeSource.broken = set()

    guilds: dict[int, FakeGuild] = {}
    client = SimpleNamespace(
        user=SimpleNamespace(id=BOT_ID),
        loop=asyncio.get_running_loop(),
        guilds=guilds,
        get_guild=guilds.get,
        voice_clients=[],
    )
    cog = MusicBot(client, music_service=service)
    cog.check_inactivity.cancel()
    w = World(cog, service, client)

    async def fake_extract(search, file_url, file_name):
        if not search:
            return None, "You need to provide a search query or a file!"
        if search == "missing":
            return None, "Nothing found for: `missing`"
        w.results[search] = make_track(search)
        return w.results[search], None

    monkeypatch.setattr(service, "extract_track_info", fake_extract)
    return w


# --- /play ---------------------------------------------------------------


@pytest.mark.parametrize("search", [None, "missing"])
async def test_play_does_not_join_voice_for_a_request_it_cannot_play(world: World, search) -> None:
    replies = await world.play(search)

    assert len(replies) == 1
    assert world.voice.connect_kwargs == []
    assert world.service.get_session(1) is None


async def test_play_requires_the_user_to_be_in_voice(world: World) -> None:
    interaction = make_interaction(world.guild, make_member(42, None), world.text)
    await world.cog.play.callback(world.cog, interaction, search="a")

    assert interaction.followup.texts == ["You need to be in a voice channel!"]


async def test_first_play_joins_deafened_and_starts(world: World) -> None:
    replies = await world.play("a")

    assert replies == ["Now Playing 🎶"]
    assert world.voice.connect_kwargs == [{"self_deaf": True}]
    assert world.started_titles() == ["a"]


async def test_play_while_playing_queues(world: World) -> None:
    await world.play("a")
    replies = await world.play("b", user_id=7)

    assert replies == ["Added to Queue 📝"]
    assert world.started_titles() == ["a"]
    assert [t.title for t in world.service.get_session(1).queue] == ["b"]


async def test_play_from_another_channel_is_refused(world: World) -> None:
    await world.play("a")
    replies = await world.play("b", channel=world.other_voice)

    assert replies == ["I'm already in #General. Join me there to queue tracks."]
    assert "b" not in world.results  # refused before anything was downloaded


async def test_play_reports_a_failed_connection_and_deletes_the_download(world: World) -> None:
    world.voice.connect_error = TimeoutError()

    replies = await world.play("a")

    assert replies == ["I couldn't join your voice channel. Please try again."]
    assert not Path(world.results["a"].url).exists()
    assert world.service.get_session(1) is None


# --- advancing the queue --------------------------------------------------


async def test_next_track_starts_when_one_ends_and_is_announced_in_the_requesters_colour(world: World) -> None:
    world.guild.member_colors[7] = discord.Color.red()
    await world.play("a")
    await world.play("b", user_id=7)

    await world.vc.finish_track()

    assert world.started_titles() == ["a", "b"]
    assert world.text.sent == ["Now Playing 🎶: **b** - `01:00`"]
    assert not Path(world.results["a"].url).exists()  # the finished download is removed
    embed = world.cog._create_embed(world.guild, world.results["b"], "x")
    assert embed.color == discord.Color.red()


async def test_queue_running_out_is_announced(world: World) -> None:
    await world.play("a")
    await world.vc.finish_track()

    assert world.text.sent == ["Queue is empty! 🕳️"]


async def test_play_landing_as_a_track_ends_starts_exactly_one_track(world: World) -> None:
    await world.play("a")
    vc = world.vc
    after, vc.current = vc.after, None  # the track has ended; its callback has not run yet
    assert after is not None

    await asyncio.gather(world.play("b"), asyncio.get_running_loop().run_in_executor(None, after, None))
    await asyncio.sleep(0.05)

    assert world.started_titles() == ["a", "b"]
    assert world.service.get_session(1).queue == []


async def test_starting_while_a_track_plays_does_nothing(world: World) -> None:
    await world.play("a")
    await world.play("b")

    await world.cog._start_next(world.guild, announce=True)

    assert world.started_titles() == ["a"]
    assert world.text.sent == []


async def test_tracks_that_cannot_start_are_skipped(world: World, make_track) -> None:
    await world.play("a")
    for title in ("bad1", "bad2", "good"):
        world.service.add_to_queue(1, make_track(title))
    FakeSource.broken = {"bad1", "bad2"}

    await world.vc.finish_track()

    assert world.started_titles() == ["a", "good"]
    assert world.text.sent[:2] == ["Couldn't play **bad1**, skipping it.", "Couldn't play **bad2**, skipping it."]


async def test_three_failed_starts_in_a_row_stop_the_attempt(world: World, make_track) -> None:
    await world.play("a")
    for title in ("bad1", "bad2", "bad3", "bad4"):
        world.service.add_to_queue(1, make_track(title))
    FakeSource.broken = {"bad"}

    await world.vc.finish_track()

    assert world.started_titles() == ["a"]
    assert [t.title for t in world.service.get_session(1).queue] == ["bad4"]


# --- leaving voice ---------------------------------------------------------


async def test_teardown_closes_the_session_before_the_player_stops(world: World) -> None:
    """Regression: /leave used to post "Queue is empty!" or burn through queued tracks."""
    await world.play("a")
    await world.play("b")
    vc = world.vc
    vc.on_disconnect = lambda: world.cog._start_next(world.guild, announce=True)

    await world.cog._teardown(world.guild)

    assert world.text.sent == []
    assert len(vc.started) == 1  # nothing new was started on the way out
    assert world.service.get_session(1) is None
    assert not Path(world.results["b"].url).exists()
    assert 1 not in world.cog.last_channel


async def test_leave_command(world: World) -> None:
    await world.play("a")
    interaction = make_interaction(world.guild, make_member(42, world.voice), world.text)

    await world.cog.leave.callback(world.cog, interaction)
    assert interaction.response.sent == ["👋 Disconnected from voice channel!"]
    assert world.guild.voice_client is None

    again = make_interaction(world.guild, make_member(42, world.voice), world.text)
    await world.cog.leave.callback(world.cog, again)
    assert again.response.sent == ["I'm not in a voice channel!"]


async def test_being_removed_from_voice_drops_the_queue(world: World) -> None:
    """Regression: a kicked bot kept its queue and played it on the next /play."""
    await world.play("a")
    await world.play("b")
    bot_member = SimpleNamespace(id=BOT_ID, guild=world.guild)

    await world.cog.on_voice_state_update(
        bot_member,
        SimpleNamespace(channel=world.voice),
        SimpleNamespace(channel=None),
    )

    assert world.service.get_session(1) is None
    assert not Path(world.results["b"].url).exists()


async def test_skip(world: World) -> None:
    await world.play("a")
    interaction = make_interaction(world.guild, make_member(42, world.voice), world.text)

    await world.cog.skip.callback(world.cog, interaction)

    assert interaction.response.sent == ["⏭️ Skipped!"]
    assert not world.vc.is_playing()


# --- idle disconnect ---------------------------------------------------------


async def test_idle_loop_keeps_playing_guilds_and_leaves_idle_ones(world: World, config) -> None:
    await world.play("a")
    vc = world.vc
    world.client.voice_clients.append(vc)
    session = world.service.get_session(1)
    assert session is not None
    long_ago = timedelta(seconds=config.INACTIVITY_TIMER + 5)

    # A track longer than the timer is still playing: stay.
    session.last_activity -= long_ago
    await world.cog.check_inactivity.coro(world.cog)
    assert vc.is_connected()

    # It ends: the full timer runs from now, not from when it started.
    vc.current = None
    await world.cog.check_inactivity.coro(world.cog)
    assert vc.is_connected()

    # Nothing has played for the whole timer: leave and forget the guild.
    session.last_activity -= long_ago
    await world.cog.check_inactivity.coro(world.cog)
    assert not vc.is_connected()
    assert world.service.get_session(1) is None


async def test_idle_loop_forgets_guilds_the_bot_is_no_longer_in(world: World, config) -> None:
    gone = world.service.open_session(555)
    gone.last_activity -= timedelta(seconds=config.INACTIVITY_TIMER + 5)

    await world.cog.check_inactivity.coro(world.cog)

    assert world.service.get_session(555) is None
