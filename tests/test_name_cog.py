from types import SimpleNamespace

import discord
import pytest

from cogs.name_cog import NameChanger
from services.name_service import NameService
from tests.conftest import FakeGuild, make_interaction

BOT_USER = "the-bot"
FORBIDDEN = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "missing permissions")


def renamable_member(error: Exception | None = None) -> discord.Member:
    class _Member(discord.Member):
        id = 5
        guild = SimpleNamespace(id=1)
        new_nick: str | None = None

        def __init__(self) -> None:
            pass

        async def edit(self, *, nick: str | None = None, **_: object) -> None:
            if error:
                raise error
            type(self).new_nick = nick

    return _Member()


class PurgeChannel(discord.TextChannel):
    id = 3

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.limits: list[int | None] = []

    async def purge(self, *, limit: int | None = 100, check=None, **_: object):
        self.limits.append(limit)
        if self.error:
            raise self.error
        history = [SimpleNamespace(author=BOT_USER)] * 4 + [SimpleNamespace(author="someone")] * 6
        return [m for m in history[:limit] if check(m)]


@pytest.fixture
def cog() -> NameChanger:
    return NameChanger(SimpleNamespace(user=BOT_USER), name_service=NameService())


async def test_name_renames_the_member_who_ran_it(cog: NameChanger) -> None:
    member = renamable_member()
    interaction = make_interaction(FakeGuild(), member)

    await cog.name.callback(cog, interaction)

    nick = type(member).new_nick
    assert nick and interaction.followup.texts == [f"Changed your nickname to: `{nick}`"]


async def test_name_explains_when_discord_refuses(cog: NameChanger) -> None:
    interaction = make_interaction(FakeGuild(), renamable_member(FORBIDDEN))

    await cog.name.callback(cog, interaction)

    assert interaction.followup.texts == ["I'm not allowed to change your nickname! 😭"]


async def test_name_always_answers_outside_a_server(cog: NameChanger) -> None:
    interaction = make_interaction(None, SimpleNamespace(id=1))

    await cog.name.callback(cog, interaction)

    assert interaction.followup.texts == ["This command can only be used in a server!"]


async def test_clean_counts_only_bot_messages_and_replies_privately(cog: NameChanger) -> None:
    channel = PurgeChannel()
    interaction = make_interaction(FakeGuild(), renamable_member(), channel)

    await cog.clean.callback(cog, interaction, limit=100)

    assert interaction.response.deferred_ephemeral is True
    assert interaction.followup.sent == [("Deleted `4` messages! 🧹", True)]
    assert channel.limits == [100]


async def test_clean_reports_missing_permission(cog: NameChanger) -> None:
    interaction = make_interaction(FakeGuild(), renamable_member(), PurgeChannel(FORBIDDEN))

    await cog.clean.callback(cog, interaction, limit=5)

    assert interaction.followup.texts == ["I don't have permission to delete messages!"]


async def test_clean_refuses_channels_without_messages(cog: NameChanger) -> None:
    interaction = make_interaction(FakeGuild(), renamable_member(), SimpleNamespace(id=1))

    await cog.clean.callback(cog, interaction, limit=5)

    assert interaction.followup.texts == ["This command can't be used in this kind of channel!"]


def test_clean_is_restricted_and_bounded(cog: NameChanger) -> None:
    command = cog.clean
    limit = command.parameters[0]

    assert command.default_permissions is not None and command.default_permissions.manage_messages
    assert command.guild_only
    assert (limit.min_value, limit.max_value) == (1, 500)
