from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import discord

from schemas.effects import PITCH_MAX, PITCH_MIN, SPEED_MAX, SPEED_MIN, Effects
from schemas.track import Track


class ControlError(Exception):
    """A player control could not be carried out; the message is shown to the user who pressed it."""


@dataclass(frozen=True)
class PanelState:
    """What the control panel shows about a guild's playback."""

    paused: bool
    effects: Effects
    # False for tracks that cannot be restarted mid-play (anything that is not a local download).
    effects_available: bool


class PlayerActions(Protocol):
    """What the control panel needs from the player. Each action raises :class:`ControlError` on refusal."""

    def toggle_pause(self, guild: discord.Guild) -> None: ...

    def skip_current(self, guild: discord.Guild) -> Track: ...

    def change_effects(self, guild: discord.Guild, change: Callable[[Effects], Effects]) -> None: ...

    def panel_state(self, guild: discord.Guild) -> PanelState: ...


class PlayerControls(discord.ui.View):
    """Buttons under a "Now Playing" message: pause, skip, and the audio effects.

    The view holds no playback state. Every press acts on whatever the guild is
    playing at that moment, and the labels are redrawn from the player afterwards.
    """

    def __init__(self, player: PlayerActions, state: PanelState) -> None:
        # No timeout: the panel must outlast a long or paused track. The cog stops it.
        super().__init__(timeout=None)
        self._player = player
        self.message: discord.Message | None = None
        self._render(state)

    def _render(self, state: PanelState) -> None:
        """Set every button's label, colour and availability from ``state``."""
        effects = state.effects
        on, off = discord.ButtonStyle.success, discord.ButtonStyle.secondary

        self.pause_button.label = "Resume" if state.paused else "Pause"
        self.pause_button.emoji = "▶️" if state.paused else "⏸️"
        self.pause_button.style = on if state.paused else off

        self.bass_button.label = f"Bass: +{effects.bass_db} dB" if effects.bass_db else "Bass: Off"
        self.bass_button.style = on if effects.bass_db else off

        self.reverb_button.label = "Reverb: On" if effects.reverb else "Reverb: Off"
        self.reverb_button.style = on if effects.reverb else off

        # Speed and pitch each get a row: minus, the current value (press to return to normal), plus.
        self.speed_button.label = f"Speed: {effects.speed:g}×"
        self.speed_button.style = on if effects.speed != 1.0 else off
        self.pitch_button.label = f"Pitch: {effects.pitch_semitones:+d}" if effects.pitch_semitones else "Pitch: 0"
        self.pitch_button.style = on if effects.pitch_semitones else off

        available = state.effects_available
        self.bass_button.disabled = self.reverb_button.disabled = not available
        self.reset_button.disabled = not (available and effects.is_active)
        self.speed_button.disabled = not (available and effects.speed != 1.0)
        self.slower_button.disabled = not (available and effects.speed > SPEED_MIN)
        self.faster_button.disabled = not (available and effects.speed < SPEED_MAX)
        self.pitch_button.disabled = not (available and effects.pitch_semitones != 0)
        self.lower_button.disabled = not (available and effects.pitch_semitones > PITCH_MIN)
        self.higher_button.disabled = not (available and effects.pitch_semitones < PITCH_MAX)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Only people listening with the bot may use the controls."""
        guild, user = interaction.guild, interaction.user
        voice_client = guild.voice_client if guild else None
        listening = (
            voice_client is not None
            and isinstance(user, discord.Member)
            and user.voice is not None
            and user.voice.channel == voice_client.channel
        )
        if not listening:
            await interaction.response.send_message("Join my voice channel to use the controls.", ephemeral=True)
        return listening

    async def _apply(self, interaction: discord.Interaction, action: Callable[[discord.Guild], object]) -> None:
        """Run a control, then redraw the panel, or tell the presser why it was refused."""
        guild = interaction.guild
        if guild is None:
            return
        try:
            action(guild)
        except ControlError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self._render(self._player.panel_state(guild))
        await interaction.response.edit_message(view=self)

    async def _apply_effect(self, interaction: discord.Interaction, change: Callable[[Effects], Effects]) -> None:
        await self._apply(interaction, lambda guild: self._player.change_effects(guild, change))

    @discord.ui.button(row=0)
    async def pause_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply(interaction, self._player.toggle_pause)

    @discord.ui.button(label="Skip", emoji="⏭️", style=discord.ButtonStyle.secondary, row=0)
    async def skip_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        try:
            track = self._player.skip_current(guild)
        except ControlError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        # Public, unlike the other controls: everyone hears a skip, so everyone sees who did it.
        await interaction.response.send_message(f"⏭️ {interaction.user.display_name} skipped **{track.title}**")

    @discord.ui.button(row=1)
    async def bass_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, Effects.with_next_bass)

    @discord.ui.button(row=1)
    async def reverb_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, Effects.with_reverb_toggled)

    @discord.ui.button(label="Reset effects", style=discord.ButtonStyle.secondary, row=1)
    async def reset_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda _: Effects())

    @discord.ui.button(emoji="➖", style=discord.ButtonStyle.secondary, row=2)
    async def slower_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda effects: effects.with_speed_stepped(-1))

    @discord.ui.button(row=2)
    async def speed_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda effects: effects.model_copy(update={"speed": 1.0}))

    @discord.ui.button(emoji="➕", style=discord.ButtonStyle.secondary, row=2)
    async def faster_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda effects: effects.with_speed_stepped(1))

    @discord.ui.button(emoji="➖", style=discord.ButtonStyle.secondary, row=3)
    async def lower_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda effects: effects.with_pitch_stepped(-1))

    @discord.ui.button(row=3)
    async def pitch_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda effects: effects.model_copy(update={"pitch_semitones": 0}))

    @discord.ui.button(emoji="➕", style=discord.ButtonStyle.secondary, row=3)
    async def higher_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._apply_effect(interaction, lambda effects: effects.with_pitch_stepped(1))
