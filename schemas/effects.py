from pydantic import BaseModel, ConfigDict, Field

from utils.helper import PROJECT_ROOT

# The values each control steps through, in the order a button press visits them.
BASS_STEPS_DB = (0, 6, 12)
# Speed and pitch are raised and lowered one step at a time between these limits.
SPEED_MIN, SPEED_MAX, SPEED_STEP = 0.5, 2.0, 0.25
PITCH_MIN, PITCH_MAX = -12, 12

# The reverb is a convolution with this impulse response: 1.6 s of stereo noise
# decaying exponentially, band-limited to 250 Hz - 6 kHz, after a 20 ms pre-delay.
# A different room is a different file. This one was made with:
#   ffmpeg -f lavfi -i anoisesrc=d=1.6:c=white:a=0.5:seed=11:r=48000 \
#          -f lavfi -i anoisesrc=d=1.6:c=white:a=0.5:seed=29:r=48000 -filter_complex \
#          "[0][1]join=inputs=2:channel_layout=stereo,volume='exp(-4.3*t)':eval=frame,\
#           highpass=f=250,lowpass=f=6000,adelay=20:all=1" -c:a pcm_s16le hall_ir.wav
REVERB_IMPULSE_RESPONSE = PROJECT_ROOT / "utils" / "hall_ir.wav"
# How loud the reverberated signal is mixed in under the untouched one.
_REVERB_WET_LEVEL = 0.22


def _step_after[T](steps: tuple[T, ...], current: T) -> T:
    """Return the step following ``current``, wrapping round; an unlisted value restarts the cycle."""
    index = steps.index(current) if current in steps else -1
    return steps[(index + 1) % len(steps)]


class Effects(BaseModel):
    """The audio effects applied to a guild's playback.

    Immutable: changing an effect makes a new value. The only place that knows
    how an effect is expressed as FFmpeg filters.
    """

    model_config = ConfigDict(frozen=True)

    bass_db: int = Field(default=0, ge=0, le=12, description="Low-shelf boost in decibels")
    speed: float = Field(default=1.0, ge=SPEED_MIN, le=SPEED_MAX, description="Tempo multiplier; pitch is kept")
    pitch_semitones: int = Field(default=0, ge=PITCH_MIN, le=PITCH_MAX, description="Pitch shift; tempo is kept")
    reverb: bool = False

    @property
    def is_active(self) -> bool:
        """Whether any effect differs from plain playback."""
        return self != Effects()

    def with_next_bass(self) -> "Effects":
        return self.model_copy(update={"bass_db": _step_after(BASS_STEPS_DB, self.bass_db)})

    def with_speed_stepped(self, direction: int) -> "Effects":
        """Return these effects one speed step faster (``direction`` 1) or slower (-1), stopping at the limits."""
        speed = round(self.speed + direction * SPEED_STEP, 2)
        return self.model_copy(update={"speed": min(max(speed, SPEED_MIN), SPEED_MAX)})

    def with_pitch_stepped(self, direction: int) -> "Effects":
        """Return these effects one semitone higher (``direction`` 1) or lower (-1), stopping at the limits."""
        return self.model_copy(
            update={"pitch_semitones": min(max(self.pitch_semitones + direction, PITCH_MIN), PITCH_MAX)}
        )

    def with_reverb_toggled(self) -> "Effects":
        return self.model_copy(update={"reverb": not self.reverb})

    def filter_chain(self) -> str | None:
        """Return the FFmpeg ``-af`` filter chain for these effects, or ``None`` for plain playback."""
        filters: list[str] = []
        if self.speed != 1.0 or self.pitch_semitones:
            # One Rubber Band instance does both. It costs more CPU than atempo but stretches more cleanly.
            filters.append(f"rubberband=tempo={self.speed:g}:pitch={2 ** (self.pitch_semitones / 12):.5f}")
        if self.bass_db:
            # Turn the whole signal down by half the boost first, so the boosted lows have headroom.
            filters.append(f"volume={-self.bass_db / 2:g}dB")
            filters.append(f"bass=g={self.bass_db}:f=110:w=0.6")
        if self.reverb:
            # Split the signal, convolve one copy with the room, and mix it back under the other.
            # (dry=10:wet=10 is afir's unity gain.)
            filters.append(
                f"asplit[dry][send];amovie='{REVERB_IMPULSE_RESPONSE}'[room];"
                f"[send][room]afir=dry=10:wet=10[wet];"
                f"[dry][wet]amix=inputs=2:weights='1 {_REVERB_WET_LEVEL}':normalize=0"
            )
        if self.bass_db or self.reverb:
            # Both add energy; catch the peaks instead of clipping. level=0: do not re-amplify.
            filters.append("alimiter=limit=0.95:level=0")
        return ",".join(filters) or None
