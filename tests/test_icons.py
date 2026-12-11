import hashlib
from types import SimpleNamespace

import discord

from cogs import icons
from cogs.icons import ICON_DIR, Icons, sync_icons

BUTTON_ICONS = ("pause", "play", "skip", "effects", "minus", "plus", "reset", "close")


def emoji_name(icon: str) -> str:
    digest = hashlib.sha1((ICON_DIR / f"{icon}.png").read_bytes()).hexdigest()[:6]
    return f"shark_{icon}_{digest}"


class FakeEmoji:
    def __init__(self, name: str, emoji_id: int, deleted: list[str]) -> None:
        self.name, self.id, self._deleted = name, emoji_id, deleted

    async def delete(self) -> None:
        self._deleted.append(self.name)


class FakeClient:
    def __init__(self, existing: list[str], *, fail_uploads: bool = False) -> None:
        self.deleted: list[str] = []
        self.created: list[str] = []
        self.fail_uploads = fail_uploads
        self.existing = [FakeEmoji(name, 100 + index, self.deleted) for index, name in enumerate(existing)]

    async def fetch_application_emojis(self) -> list[FakeEmoji]:
        return self.existing

    async def create_application_emoji(self, *, name: str, image: bytes) -> FakeEmoji:
        if self.fail_uploads:
            raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "no")
        assert image.startswith(b"\x89PNG") and len(image) < 256_000  # Discord's emoji size limit
        self.created.append(name)
        return FakeEmoji(name, 500 + len(self.created), self.deleted)


def test_every_icon_the_buttons_use_is_shipped_and_has_a_fallback() -> None:
    shipped = {path.stem for path in ICON_DIR.glob("*.png")}
    assert set(BUTTON_ICONS) <= shipped
    assert set(icons._FALLBACK) == set(BUTTON_ICONS)
    assert {f"bar_{piece}_{state}" for piece in ("left", "mid", "right") for state in ("on", "off")} <= shipped


def test_without_custom_emoji_standard_ones_are_used() -> None:
    plain = Icons()

    assert plain["pause"] == discord.PartialEmoji(name="⏸️")
    assert plain.progress_bar(0.0) == "▱" * 12
    assert plain.progress_bar(0.5) == "▰" * 6 + "▱" * 6
    assert plain.progress_bar(7) == "▰" * 12


def test_custom_progress_bar_has_rounded_ends_and_fills_from_the_left() -> None:
    names = [f"bar_{piece}_{state}" for piece in ("left", "mid", "right") for state in ("on", "off")]
    custom = Icons({name: discord.PartialEmoji(name=name, id=index) for index, name in enumerate(names, 1)})

    pieces = custom.progress_bar(0.25).replace("><", ">,<").split(",")

    assert pieces == ["<:bar_left_on:1>"] + ["<:bar_mid_on:3>"] * 2 + ["<:bar_mid_off:4>"] * 8 + ["<:bar_right_off:6>"]
    assert custom.progress_bar(1.0).endswith("<:bar_right_on:5>")


async def test_sync_uploads_what_is_missing_reuses_what_exists_and_removes_its_own_stale_emoji() -> None:
    client = FakeClient([emoji_name("pause"), "shark_pause_000000", "someone_elses_emoji"])

    synced = await sync_icons(client)

    assert emoji_name("pause") not in client.created and emoji_name("play") in client.created
    assert len(client.created) == len(list(ICON_DIR.glob("*.png"))) - 1
    assert client.deleted == ["shark_pause_000000"]  # an older drawing of ours; other emoji are left alone
    assert synced["pause"] == discord.PartialEmoji(name=emoji_name("pause"), id=100)
    assert synced["play"].id is not None
    assert "<:shark_bar_" in synced.progress_bar(0.5)


async def test_bot_still_gets_working_icons_when_discord_refuses_the_uploads() -> None:
    synced = await sync_icons(FakeClient([], fail_uploads=True))

    assert synced["skip"] == discord.PartialEmoji(name="⏭️")
    assert synced.progress_bar(1.0) == "▰" * 12
