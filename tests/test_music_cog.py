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
from cogs.player_view import ControlError, PlayerControls
from schemas.effects import Effects
from schemas.track import Track, TrackSource
from services.music_service import MusicService
from tests.conftest import FakeGuild, FakeTextChannel, FakeVoiceChannel, FakeVoiceClient, make_interaction, make_member

BOT_ID = 999


class FakeSource:
    """Stands in for PositionedAudio; fails to start for titles listed in ``broken``."""

    broken: ClassVar[set[str]] = set()

    def __init__(self, track: Track, *, start: float = 0.0, speed: float = 1.0, **ffmpeg: object) -> None:
        if any(name in track.url for name in FakeSource.broken):
            raise discord.ClientException("ffmpeg was not found.")
        self.track, self.url = track, track.url
        self.start, self.speed, self.ffmpeg = start, speed, ffmpeg
        self.position = start
        self.cleaned_up = False

    def cleanup(self) -> None:
        self.cleaned_up = True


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
    monkeypatch.setattr(music_cog, "PositionedAudio", FakeSource)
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

    await world.cog._start_next(world.guild)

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
    vc.on_disconnect = lambda: world.cog._start_next(world.guild)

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


# --- control panel -----------------------------------------------------------


def panel_of(world: World) -> PlayerControls:
    panel = world.cog._panels[1]
    assert isinstance(panel, PlayerControls)
    return panel


async def press(world: World, button, *, user_channel: FakeVoiceChannel | None | str = "same"):
    """Press a panel button as a member; returns the interaction so replies can be inspected."""
    channel = world.voice if user_channel == "same" else user_channel
    interaction = make_interaction(world.guild, make_member(42, channel), world.text)
    if await panel_of(world).interaction_check(interaction):
        await button.callback(interaction)
    return interaction


async def test_now_playing_carries_the_panel_and_only_the_latest_message_keeps_it(world: World) -> None:
    await world.play("a")
    await world.play("b")
    first = world.text.messages[0]
    assert first.view is panel_of(world)
    assert world.text.messages[1].view is None  # "Added to Queue" has no buttons

    await world.vc.finish_track()

    assert first.view is None
    assert world.text.messages[-1].view is panel_of(world)

    await world.vc.finish_track()  # queue runs out

    assert all(message.view is None for message in world.text.messages)
    assert world.cog._panels == {}


async def test_leaving_removes_the_panel(world: World) -> None:
    await world.play("a")
    message = world.text.messages[0]

    await world.cog._teardown(world.guild)

    assert message.view is None
    assert world.cog._panels == {}


async def test_a_failed_first_track_is_reported_as_the_command_reply(world: World) -> None:
    FakeSource.broken = {"a"}

    replies = await world.play("a")

    assert replies == ["Couldn't play **a**, skipping it.", "Queue is empty! 🕳️"]
    assert world.text.sent == []


async def test_pause_button_pauses_and_resumes(world: World) -> None:
    await world.play("a")
    panel = panel_of(world)

    interaction = await press(world, panel.pause_button)
    assert world.vc.is_paused()
    assert panel.pause_button.label == "Resume"
    assert interaction.response.edited_views == [panel]

    await press(world, panel.pause_button)
    assert world.vc.is_playing()
    assert panel.pause_button.label == "Pause"


async def test_play_while_paused_queues_instead_of_starting_a_second_player(world: World) -> None:
    await world.play("a")
    world.cog.toggle_pause(world.guild)

    replies = await world.play("b")

    assert replies == ["Added to Queue 📝"]
    assert world.started_titles() == ["a"]


async def test_skip_button_works_while_paused_and_says_who_skipped(world: World) -> None:
    await world.play("a")
    await world.play("b")
    world.cog.toggle_pause(world.guild)

    interaction = await press(world, panel_of(world).skip_button)

    assert interaction.response.sent == ["⏭️ Ann skipped **a**"]
    assert interaction.response.ephemeral == [False]
    assert world.vc.current is None


async def test_controls_are_refused_to_people_not_listening(world: World) -> None:
    await world.play("a")

    for elsewhere in (None, world.other_voice):
        interaction = await press(world, panel_of(world).pause_button, user_channel=elsewhere)
        assert interaction.response.sent == ["Join my voice channel to use the controls."]
        assert interaction.response.ephemeral == [True]
    assert world.vc.is_playing()


async def test_effect_button_restarts_the_track_where_it_was(world: World) -> None:
    await world.play("a")
    await world.play("b")
    old = world.vc.current
    old.position = 30.0
    panel = panel_of(world)

    interaction = await press(world, panel.bass_button)

    new = world.vc.current
    assert new is not old
    assert new.track is old.track and new.start == 30.0
    assert "bass=g=6" in new.ffmpeg["options"] and "-ss 30.000" in new.ffmpeg["before_options"]
    assert world.started_titles() == ["a"]  # swapped in place: the queue did not advance
    assert panel.bass_button.label == "Bass: +6 dB"
    assert interaction.response.edited_views == [panel]
    await asyncio.sleep(music_cog._REPLACED_SOURCE_GRACE + 0.1)
    assert old.cleaned_up and not new.cleaned_up


async def test_effects_carry_over_to_the_next_track_and_reset_clears_them(world: World, monkeypatch) -> None:
    monkeypatch.setattr(music_cog, "_EFFECT_COOLDOWN", 0.0)
    await world.play("a")
    await world.play("b")
    await press(world, panel_of(world).faster_button)

    await world.vc.finish_track()

    assert world.vc.current.speed == 1.25
    assert "rubberband=tempo=1.25" in world.vc.current.ffmpeg["options"]
    panel = panel_of(world)
    assert panel.speed_button.label == "Speed: 1.25×"
    assert not panel.reset_button.disabled

    await press(world, panel.reset_button)

    assert world.service.get_session(1).effects == Effects()
    assert world.vc.current.ffmpeg["options"] == "-vn"
    assert panel.reset_button.disabled


async def test_effects_cannot_be_changed_twice_in_quick_succession(world: World) -> None:
    await world.play("a")
    panel = panel_of(world)
    await press(world, panel.bass_button)
    source = world.vc.current

    interaction = await press(world, panel.reverb_button)

    assert interaction.response.sent == ["Effects were changed a moment ago. Try again in a second."]
    assert world.vc.current is source
    assert world.service.get_session(1).effects == Effects(bass_db=6)


async def test_changing_an_effect_keeps_a_paused_track_paused(world: World) -> None:
    await world.play("a")
    world.cog.toggle_pause(world.guild)

    world.cog.change_effects(world.guild, Effects.with_reverb_toggled)

    assert world.vc.is_paused()


async def test_an_effect_chosen_in_the_last_seconds_waits_for_the_next_track(world: World) -> None:
    await world.play("a")
    source = world.vc.current
    source.position = 59.5  # of 60

    world.cog.change_effects(world.guild, Effects.with_next_bass)

    assert world.vc.current is source
    assert world.service.get_session(1).effects == Effects(bass_db=6)


async def test_effect_that_cannot_start_ffmpeg_leaves_playback_and_settings_alone(world: World) -> None:
    await world.play("a")
    source = world.vc.current
    FakeSource.broken = {"a"}

    with pytest.raises(ControlError):
        world.cog.change_effects(world.guild, Effects.with_next_bass)

    assert world.vc.current is source
    assert world.service.get_session(1).effects == Effects()


async def test_tracks_that_are_not_downloads_get_no_effects(world: World, make_track) -> None:
    await world.play("a")
    world.service.get_session(1).effects = Effects(bass_db=12)
    world.service.add_to_queue(1, make_track("stream", source=TrackSource.STREAM))

    await world.vc.finish_track()

    assert world.vc.current.ffmpeg["options"] == "-vn"
    panel = panel_of(world)
    assert all(button.disabled for button in panel.children if button.row != 0)
    assert not panel.pause_button.disabled and not panel.skip_button.disabled
    with pytest.raises(ControlError, match="YouTube"):
        world.cog.change_effects(world.guild, Effects.with_next_bass)


async def test_controls_with_nothing_playing_say_so(world: World) -> None:
    await world.play("a")
    panel = panel_of(world)
    world.vc.stop()

    interaction = await press(world, panel.pause_button)

    assert interaction.response.sent == ["Nothing is playing!"]


async def test_speed_and_pitch_rows_raise_lower_and_return_to_normal(world: World, monkeypatch) -> None:
    monkeypatch.setattr(music_cog, "_EFFECT_COOLDOWN", 0.0)
    await world.play("a")
    panel = panel_of(world)
    assert panel.speed_button.disabled and panel.pitch_button.disabled  # nothing to return to yet

    await press(world, panel.slower_button)
    await press(world, panel.slower_button)
    assert panel.speed_button.label == "Speed: 0.5×"
    assert panel.slower_button.disabled and not panel.faster_button.disabled  # at the lower limit

    await press(world, panel.higher_button)
    await press(world, panel.higher_button)
    await press(world, panel.lower_button)
    assert panel.pitch_button.label == "Pitch: +1"
    assert world.service.get_session(1).effects == Effects(speed=0.5, pitch_semitones=1)

    await press(world, panel.speed_button)  # the value button puts that one effect back to normal
    assert world.service.get_session(1).effects == Effects(pitch_semitones=1)
    assert panel.speed_button.label == "Speed: 1×" and panel.speed_button.disabled
