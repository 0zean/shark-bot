import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import discord
from discord import ui

from cogs.icons import Icons
from schemas.effects import PITCH_MAX, PITCH_MIN, SPEED_MAX, SPEED_MIN, Effects
from schemas.track import Track
from utils.helper import convert_time

logger = logging.getLogger(__name__)

# An effects panel nobody has touched for this long removes itself.
_EFFECTS_PANEL_TIMEOUT = 300.0

_ON, _OFF = discord.ButtonStyle.success, discord.ButtonStyle.secondary


class ControlError(Exception):
    """A player control could not be carried out; the message is shown to the user who pressed it."""


@dataclass(frozen=True)
class PanelState:
    """What the controls show about a guild's playback."""

    paused: bool
    # Seconds into the track, or None when the track's progress is not shown.
    position: float | None
    effects: Effects
    # False for tracks that cannot be restarted mid-play (anything that is not a local download).
    effects_available: bool


class PlayerActions(Protocol):
    """What the controls need from the player. The synchronous actions raise :class:`ControlError` on refusal."""

    def toggle_pause(self, guild: discord.Guild) -> None: ...

    def skip_current(self, guild: discord.Guild) -> Track: ...

    def change_effects(self, guild: discord.Guild, change: Callable[[Effects], Effects]) -> None: ...

    def panel_state(self, guild: discord.Guild) -> PanelState: ...

    async def refresh_card(self, guild: discord.Guild) -> None: ...


class _Button(ui.Button):
    """A button that runs the coroutine function it was given."""

    def __init__(self, action: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


async def _is_listening(interaction: discord.Interaction) -> bool:
    """Only people listening with the bot may use the controls; anyone else is told so."""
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


def _effects_summary(state: PanelState, icons: Icons) -> str:
    """One small line saying which effects everyone is hearing."""
    if not state.effects_available:
        return f"-# {icons['effects']} Effects are not available for this track"
    effects = state.effects
    active = [
        f"Bass +{effects.bass_db} dB" if effects.bass_db else "",
        "Reverb" if effects.reverb else "",
        f"Speed {effects.speed:g}×" if effects.speed != 1.0 else "",
        f"Pitch {effects.pitch_semitones:+d}" if effects.pitch_semitones else "",
    ]
    return f"-# {icons['effects']} " + (" · ".join(part for part in active if part) or "No effects")


def _progress_line(position: float, track: Track, icons: Icons) -> str:
    """The progress bar and elapsed time for a track whose length is known."""
    duration = track.duration or 0
    elapsed = min(int(position), duration)
    return f"{icons.progress_bar(elapsed / duration if duration else 0.0)} `{convert_time(elapsed)}`"


class NowPlayingCard(ui.LayoutView):
    """The public "Now Playing" message: the track, the effects in use, and pause / skip / effects buttons.

    The card holds no playback state. Every press acts on whatever the guild is
    playing at that moment, and the card is redrawn from the player afterwards.
    """

    title = "Now Playing 🎶"

    def __init__(
        self, player: PlayerActions, track: Track, state: PanelState, *, colour: discord.Colour, icons: Icons
    ) -> None:
        # No timeout: the card must outlast a long or paused track. The cog retires it.
        super().__init__(timeout=None)
        self._player = player
        self._track = track
        self._icons = icons
        self.message: discord.Message | None = None
        self.description = f"**{track.title}** - `{convert_time(track.duration)}`"

        heading: ui.TextDisplay = ui.TextDisplay(f"### {self.title}\n{self.description}")
        # Present only while the track is in progress and its progress can be shown.
        self._progress_line: ui.TextDisplay | None = (
            ui.TextDisplay(_progress_line(state.position, track, icons)) if state.position is not None else None
        )
        self._effects_line: ui.TextDisplay = ui.TextDisplay(_effects_summary(state, icons))
        self.pause_button = _Button(self._toggle_pause)
        self.skip_button = _Button(self._skip, emoji=icons["skip"])
        self.effects_button = _Button(self._open_effects, label="Effects", emoji=icons["effects"])
        self._separator: ui.Separator = ui.Separator()
        self._buttons: ui.ActionRow = ui.ActionRow(self.pause_button, self.skip_button, self.effects_button)

        self.container: ui.Container = ui.Container(accent_colour=colour)
        texts = [line for line in (heading, self._progress_line, self._effects_line) if line is not None]
        # The text lines sit beside the thumbnail when there is one, directly in the card otherwise.
        self._text_parent: ui.Section | ui.Container = self.container
        if track.thumbnail_url:
            self._text_parent = ui.Section(*texts, accessory=ui.Thumbnail(track.thumbnail_url))
            self.container.add_item(self._text_parent)
        else:
            for line in texts:
                self.container.add_item(line)
        self.container.add_item(self._separator)
        self.container.add_item(self._buttons)
        self.add_item(self.container)
        self._render(state)

    @property
    def has_controls(self) -> bool:
        """Whether the card still shows its buttons."""
        return self._buttons in self.container.children

    @property
    def shows_progress(self) -> bool:
        """Whether the card has a progress bar that needs keeping up to date."""
        return self._progress_line is not None

    def _render(self, state: PanelState) -> None:
        if self._progress_line is not None and state.position is not None:
            self._progress_line.content = _progress_line(state.position, self._track, self._icons)
        self._effects_line.content = _effects_summary(state, self._icons)
        self.pause_button.emoji = self._icons["play" if state.paused else "pause"]
        self.effects_button.disabled = not state.effects_available

    async def _edit_message(self) -> None:
        """Redraw the posted card. Best effort: the message may be gone."""
        if self.message is None:
            return
        try:
            # Through the channel, not the message object: a message sent as a command
            # reply can only edit itself for 15 minutes, and a track may be longer.
            await self.message.channel.get_partial_message(self.message.id).edit(view=self)  # type: ignore[union-attr]
        except discord.HTTPException:
            logger.debug("Could not update the Now Playing card")

    async def refresh(self, state: PanelState) -> None:
        """Redraw the card after playback changed somewhere other than its own buttons."""
        self._render(state)
        await self._edit_message()

    async def retire(self) -> None:
        """Take the buttons off the card and stop listening for presses; the track details stay."""
        self.stop()
        if self.has_controls:
            self.container.remove_item(self._separator)
            self.container.remove_item(self._buttons)
        if self._progress_line is not None:
            # A bar frozen part-way would read as "still playing".
            self._text_parent.remove_item(self._progress_line)
            self._progress_line = None
        await self._edit_message()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _is_listening(interaction)

    async def _toggle_pause(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        try:
            self._player.toggle_pause(guild)
            state = self._player.panel_state(guild)
        except ControlError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self._render(state)
        await interaction.response.edit_message(view=self)

    async def _skip(self, interaction: discord.Interaction) -> None:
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

    async def _open_effects(self, interaction: discord.Interaction) -> None:
        """Show the presser their own effects panel."""
        guild = interaction.guild
        if guild is None:
            return
        try:
            state = self._player.panel_state(guild)
        except ControlError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        panel = EffectsPanel(self._player, state, opened_by=interaction, icons=self._icons)
        await interaction.response.send_message(view=panel, ephemeral=True)


class EffectsPanel(ui.LayoutView):
    """The effects controls, shown only to the person who opened them.

    The effects themselves are the guild's: a change is heard by everyone and is
    written on the public card. Two people may have a panel open; each panel is
    redrawn from the player whenever its owner presses something.
    """

    def __init__(
        self, player: PlayerActions, state: PanelState, *, opened_by: discord.Interaction, icons: Icons
    ) -> None:
        super().__init__(timeout=_EFFECTS_PANEL_TIMEOUT)
        self._player = player
        # The most recent interaction is the only handle on a message nobody else can see.
        self._last_interaction = opened_by

        self.bass_button = _Button(self._changer(Effects.with_next_bass))
        self.reverb_button = _Button(self._changer(Effects.with_reverb_toggled))
        self.slower_button = _Button(self._changer(lambda e: e.with_speed_stepped(-1)), emoji=icons["minus"])
        self.speed_button = _Button(self._changer(lambda e: e.model_copy(update={"speed": 1.0})))
        self.faster_button = _Button(self._changer(lambda e: e.with_speed_stepped(1)), emoji=icons["plus"])
        self.lower_button = _Button(self._changer(lambda e: e.with_pitch_stepped(-1)), emoji=icons["minus"])
        self.pitch_button = _Button(self._changer(lambda e: e.model_copy(update={"pitch_semitones": 0})))
        self.higher_button = _Button(self._changer(lambda e: e.with_pitch_stepped(1)), emoji=icons["plus"])
        self.reset_button = _Button(self._changer(lambda _: Effects()), label="Reset all", emoji=icons["reset"])
        self.close_button = _Button(self._close, label="Close", emoji=icons["close"])

        container: ui.Container = ui.Container(
            ui.TextDisplay(f"### {icons['effects']} Effects\n-# Everyone in the voice channel hears these."),
            ui.Separator(),
            ui.TextDisplay("-# Tone"),
            ui.ActionRow(self.bass_button, self.reverb_button),
            # Speed and pitch: minus, the current value (press to return to normal), plus.
            ui.TextDisplay("-# Speed"),
            ui.ActionRow(self.slower_button, self.speed_button, self.faster_button),
            ui.TextDisplay("-# Pitch"),
            ui.ActionRow(self.lower_button, self.pitch_button, self.higher_button),
            ui.Separator(),
            ui.ActionRow(self.reset_button, self.close_button),
        )
        self.add_item(container)
        self._render(state)

    def _render(self, state: PanelState) -> None:
        """Set every button's label, colour and availability from ``state``."""
        effects, available = state.effects, state.effects_available

        self.bass_button.label = f"Bass: +{effects.bass_db} dB" if effects.bass_db else "Bass: Off"
        self.bass_button.style = _ON if effects.bass_db else _OFF
        self.reverb_button.label = "Reverb: On" if effects.reverb else "Reverb: Off"
        self.reverb_button.style = _ON if effects.reverb else _OFF
        self.bass_button.disabled = self.reverb_button.disabled = not available

        self.speed_button.label = f"{effects.speed:g}×"
        self.speed_button.style = _ON if effects.speed != 1.0 else _OFF
        self.speed_button.disabled = not (available and effects.speed != 1.0)
        self.slower_button.disabled = not (available and effects.speed > SPEED_MIN)
        self.faster_button.disabled = not (available and effects.speed < SPEED_MAX)

        self.pitch_button.label = f"{effects.pitch_semitones:+d}" if effects.pitch_semitones else "0"
        self.pitch_button.style = _ON if effects.pitch_semitones else _OFF
        self.pitch_button.disabled = not (available and effects.pitch_semitones != 0)
        self.lower_button.disabled = not (available and effects.pitch_semitones > PITCH_MIN)
        self.higher_button.disabled = not (available and effects.pitch_semitones < PITCH_MAX)

        self.reset_button.disabled = not (available and effects.is_active)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Anyone may put their own panel away, even after leaving the voice channel.
        data = interaction.data
        pressed = data.get("custom_id") if isinstance(data, dict) else None
        return pressed == self.close_button.custom_id or await _is_listening(interaction)

    async def _close(self, interaction: discord.Interaction) -> None:
        """Delete the panel for the person who opened it."""
        self.stop()
        await interaction.response.defer()
        await interaction.delete_original_response()

    def _changer(self, change: Callable[[Effects], Effects]) -> Callable[[discord.Interaction], Awaitable[None]]:
        """Build a button action that applies ``change`` to the guild's effects."""

        async def apply(interaction: discord.Interaction) -> None:
            guild = interaction.guild
            if guild is None:
                return
            try:
                self._player.change_effects(guild, change)
                state = self._player.panel_state(guild)
            except ControlError as error:
                await interaction.response.send_message(str(error), ephemeral=True)
                return
            self._render(state)
            self._last_interaction = interaction
            await interaction.response.edit_message(view=self)
            await self._player.refresh_card(guild)

        return apply

    async def on_timeout(self) -> None:
        """Remove the idle panel, so no dead buttons are left behind."""
        try:
            await self._last_interaction.delete_original_response()
        except discord.HTTPException:
            pass
