"""Draw the bot's button icons and progress-bar pieces as PNGs in ``utils/icons``.

Run after changing a shape or colour:  python scripts/build_icons.py
Needs an FFmpeg built with librsvg. The bot uploads the PNGs as application
emoji when it starts (see ``cogs/icons.py``); a changed image is picked up on
the next restart.
"""

import subprocess
import tempfile
from pathlib import Path

OUTPUT = Path(__file__).resolve().parent.parent / "utils" / "icons"
SIZE = 128

# One grey for every glyph: light enough for dark-theme buttons, dark enough for light-theme ones.
GLYPH = "#a0a4ac"
BAR_FILLED = "#5865f2"  # Discord's blurple
BAR_EMPTY = "#6d6f78"


def _stroke(width: float = 2.6) -> str:
    return f'fill="none" stroke="{GLYPH}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"'


# Bodies of 24x24 SVGs.
ICONS = {
    "pause": f'<rect x="5.5" y="4.5" width="4.5" height="15" rx="1.6" fill="{GLYPH}"/>'
    f'<rect x="14" y="4.5" width="4.5" height="15" rx="1.6" fill="{GLYPH}"/>',
    "play": f'<path d="M7 5.3v13.4a1.2 1.2 0 0 0 1.8 1l11.3-6.7a1.2 1.2 0 0 0 0-2L8.8 4.300a1.200 1.200 0 0 0-1.800 1z" fill="{GLYPH}"/>',
    "skip": f'<path d="M4 5.3v13.4a1.2 1.2 0 0 0 1.8 1L15.500 13.900V18a1.750 1.750 0 0 0 3.500 0V6a1.750 1.750 0 0 0-3.500 0v4.100L5.800 4.300A1.200 1.200 0 0 0 4 5.300z" fill="{GLYPH}"/>',
    "effects": f'<path d="M4 6.500h16M4 12h16M4 17.500h16" {_stroke(2)}/>'
    f'<circle cx="9" cy="6.500" r="2.900" fill="{GLYPH}"/><circle cx="15.500" cy="12" r="2.900" fill="{GLYPH}"/>'
    f'<circle cx="8" cy="17.500" r="2.900" fill="{GLYPH}"/>',
    "minus": f'<path d="M5.500 12h13" {_stroke(3)}/>',
    "plus": f'<path d="M5.500 12h13M12 5.500v13" {_stroke(3)}/>',
    "reset": f'<path d="M19.300 12.500a7.300 7.300 0 1 1-2.300-5.800" {_stroke()}/><path d="M18.200 2.800v4.600h-4.600" {_stroke()}/>',
    "close": f'<path d="M6.500 6.500l11 11M17.500 6.500l-11 11" {_stroke(3)}/>',
}
# Progress-bar pieces: a 6-unit-high strip that touches the image edges where pieces join.
for state, colour in (("on", BAR_FILLED), ("off", BAR_EMPTY)):
    ICONS[f"bar_left_{state}"] = f'<path d="M24 9H7a3 3 0 0 0 0 6h17z" fill="{colour}"/>'
    ICONS[f"bar_mid_{state}"] = f'<rect x="0" y="9" width="24" height="6" fill="{colour}"/>'
    ICONS[f"bar_right_{state}"] = f'<path d="M0 9h17a3 3 0 0 1 0 6H0z" fill="{colour}"/>'


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for stale in OUTPUT.glob("*.png"):
        stale.unlink()
    with tempfile.TemporaryDirectory() as work:
        for name, body in ICONS.items():
            svg = Path(work) / f"{name}.svg"
            svg.write_text(
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIZE}" height="{SIZE}" viewBox="0 0 24 24">{body}</svg>'
            )
            subprocess.run(
                ["ffmpeg", "-loglevel", "error", "-y", "-i", str(svg), "-pix_fmt", "rgba", str(OUTPUT / f"{name}.png")],
                check=True,
            )
    print(f"wrote {len(ICONS)} icons to {OUTPUT}")


if __name__ == "__main__":
    main()
