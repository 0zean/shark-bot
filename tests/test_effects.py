import shlex

import pytest
from pydantic import ValidationError

from schemas.effects import BASS_STEPS_DB, PITCH_MAX, PITCH_MIN, REVERB_IMPULSE_RESPONSE, SPEED_MAX, SPEED_MIN, Effects


def test_no_effects_means_no_filter_chain() -> None:
    assert Effects().filter_chain() is None
    assert not Effects().is_active


def test_each_effect_contributes_its_filter() -> None:
    assert Effects(speed=1.5).filter_chain() == "rubberband=tempo=1.5:pitch=1.00000"
    assert Effects(pitch_semitones=12).filter_chain() == "rubberband=tempo=1:pitch=2.00000"
    assert Effects(speed=0.75, pitch_semitones=-12).filter_chain() == "rubberband=tempo=0.75:pitch=0.50000"

    bass = Effects(bass_db=12).filter_chain()
    assert bass == "volume=-6dB,bass=g=12:f=110:w=0.6,alimiter=limit=0.95:level=0"

    everything = Effects(bass_db=6, speed=0.75, pitch_semitones=2, reverb=True).filter_chain()
    assert everything is not None
    order = [everything.index(name) for name in ("rubberband=", "volume=", "bass=", "afir=", "alimiter=")]
    assert order == sorted(order)


def test_reverb_reads_an_impulse_response_that_is_shipped_with_the_bot() -> None:
    assert REVERB_IMPULSE_RESPONSE.is_file()
    assert f"amovie='{REVERB_IMPULSE_RESPONSE}'" in (Effects(reverb=True).filter_chain() or "")


def test_filter_chain_survives_the_quoting_discord_py_applies() -> None:
    chain = Effects(reverb=True).filter_chain()
    assert shlex.split(f'-vn -af "{chain}"') == ["-vn", "-af", chain]


def test_bass_steps_through_every_level_and_back_to_off() -> None:
    effects, seen = Effects(), []
    for _ in BASS_STEPS_DB:
        seen.append(effects.bass_db)
        Effects(bass_db=effects.bass_db)  # every level is a value the model accepts
        effects = effects.with_next_bass()

    assert tuple(seen) == BASS_STEPS_DB
    assert effects == Effects()


def test_speed_steps_up_and_down_and_stops_at_its_limits() -> None:
    assert Effects().with_speed_stepped(1).speed == 1.25
    assert Effects().with_speed_stepped(-1).speed == 0.75
    assert Effects().with_speed_stepped(1).with_speed_stepped(-1) == Effects()

    fastest = slowest = Effects()
    for _ in range(20):
        fastest, slowest = fastest.with_speed_stepped(1), slowest.with_speed_stepped(-1)
    assert (slowest.speed, fastest.speed) == (SPEED_MIN, SPEED_MAX)
    Effects(speed=slowest.speed), Effects(speed=fastest.speed)


def test_pitch_steps_a_semitone_at_a_time_and_stops_at_its_limits() -> None:
    assert Effects().with_pitch_stepped(1).pitch_semitones == 1
    assert Effects().with_pitch_stepped(-1).pitch_semitones == -1

    highest = lowest = Effects()
    for _ in range(30):
        highest, lowest = highest.with_pitch_stepped(1), lowest.with_pitch_stepped(-1)
    assert (lowest.pitch_semitones, highest.pitch_semitones) == (PITCH_MIN, PITCH_MAX)


def test_out_of_range_values_cannot_be_built() -> None:
    for bad in ({"speed": 3.0}, {"speed": 0.1}, {"bass_db": 40}, {"pitch_semitones": 30}):
        with pytest.raises(ValidationError):
            Effects(**bad)


def test_effects_are_immutable() -> None:
    with pytest.raises(ValidationError):
        Effects().reverb = True
