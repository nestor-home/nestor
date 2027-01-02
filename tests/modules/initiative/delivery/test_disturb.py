"""Do not disturb: asked aloud for a room or the whole home, journaled, ended by someone or at its time, and kept from
the rooms by the courier."""

import asyncio
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nestor.core import PersonId, utc_now
from nestor.modules.channels import Address
from nestor.modules.cognition.tools import ToolContext, ToolFailed
from nestor.modules.identity import Speaker
from nestor.modules.initiative import (
    DoNotDisturbBook,
    DoNotDisturbEnd,
    DoNotDisturbEnded,
    DoNotDisturbStarted,
    DoNotDisturbTools,
)
from nestor.modules.journal import Journal
from nestor.testing.journal import MemoryEventLog

MATHIS = PersonId("mathis")
SALON = Address("satellites", "salon")
ROOMS = frozenset({"salon", "chambre"})


def tools(book: DoNotDisturbBook) -> DoNotDisturbTools:
    return DoNotDisturbTools(book, rooms=lambda: ROOMS, timezone="Europe/Paris")


async def call(book: DoNotDisturbBook, name: str, arguments: Mapping[str, object], at: Address = SALON) -> Any:
    tool = next(t for t in tools(book).tools() if t.spec.name == name)
    return await tool.run(arguments, ToolContext(address=at, speaker=Speaker.account(MATHIS)))


def later(hours: float = 3) -> str:
    """A local date and time `hours` from now, as the model writes it."""
    return f"{(utc_now() + timedelta(hours=hours)).astimezone(ZoneInfo('Europe/Paris')):%Y-%m-%dT%H:%M}"


async def test_said_in_a_room_it_silences_that_room_and_is_lifted_by_whoever_asks() -> None:
    journal = Journal(MemoryEventLog())
    async with DoNotDisturbBook(journal) as book:
        started = await call(book, "do_not_disturb", {"until": later()})
        assert started["where"] == "salon"
        assert book.silenced("salon") and not book.silenced("chambre")
        await call(book, "end_do_not_disturb", {"do_not_disturb_id": started["do_not_disturb_id"]})
        assert not book.silenced("salon")
        with pytest.raises(ToolFailed):
            await call(book, "end_do_not_disturb", {"do_not_disturb_id": started["do_not_disturb_id"]})
    [begun] = await journal.history(DoNotDisturbStarted)
    [ended] = await journal.history(DoNotDisturbEnded)
    assert (begun.rooms, begun.by) == (("salon",), MATHIS)
    assert (ended.reason, ended.by) == (DoNotDisturbEnd.ENDED, MATHIS)


async def test_the_whole_home_or_named_rooms_and_never_a_room_without_a_satellite_or_a_past_time() -> None:
    async with DoNotDisturbBook(Journal(MemoryEventLog())) as book:
        home = await call(book, "do_not_disturb", {"until": later(), "home": True}, at=Address("telegram", "42"))
        assert home["where"] == "the whole home" and book.silenced("chambre") and book.silenced("bureau")
        for refused in (
            {"until": later(), "rooms": ["grenier"]},  # no satellite there
            {"until": later(-1)},  # already passed
        ):
            with pytest.raises(ToolFailed):
                await call(book, "do_not_disturb", refused)
        with pytest.raises(ToolFailed, match="which rooms"):  # written, nowhere to be "here"
            await call(book, "do_not_disturb", {"until": later()}, at=Address("telegram", "42"))


async def test_it_ends_at_its_time_even_one_that_passed_while_nestor_was_stopped() -> None:
    journal = Journal(MemoryEventLog())
    async with DoNotDisturbBook(journal) as book:
        await book.begin({"salon"}, utc_now() + timedelta(seconds=0.2), by=MATHIS)
        past = await book.begin({"chambre"}, utc_now() + timedelta(hours=1))
        assert book.silenced("salon")
        async with asyncio.timeout(2):  # written just after its time
            while not (ended := await journal.history(DoNotDisturbEnded)):
                await asyncio.sleep(0.02)
        assert not book.silenced("salon")
        assert [(e.reason, e.by) for e in ended] == [(DoNotDisturbEnd.EXPIRED, None)], "at its time, by nobody"

    clock = lambda: utc_now() + timedelta(hours=2)  # noqa: E731
    async with DoNotDisturbBook(journal, clock=clock) as restarted:
        await asyncio.sleep(0.05)
        assert not restarted.active
    assert [e.do_not_disturb_id for e in await journal.history(DoNotDisturbEnded)][-1] == past.id
