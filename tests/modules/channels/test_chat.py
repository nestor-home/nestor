"""The web's thread, as its pages hear it: whether Nestor writes and the tool it uses, until its answer ends or is
stopped; how far the account read it; a page that cannot keep up is closed rather than holding everything."""

import asyncio
from collections.abc import AsyncIterator

import pytest

import nestor.modules.channels.chat
from nestor.core import PersonId
from nestor.modules.channels import (
    Address,
    Answer,
    Assistant,
    ChatChannel,
    InboundMessage,
    Reply,
    Sender,
    ThreadSeen,
    Typing,
    Working,
)

MATHIS = PersonId("mathis")


class Writing(Reply):
    """A message written in full, then a tool it uses, then nothing more until it is stopped."""

    def __init__(self) -> None:
        self.stopped = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[Answer | Working]:
        yield Answer("Je regarde.", last=False)
        yield Working("web_search")
        await self.stopped.wait()

    async def interrupt(self, heard: str) -> None:
        self.stopped.set()


class Answers(Assistant):
    def __init__(self, reply: Reply) -> None:
        self.reply = reply

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return MATHIS

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        return self.reply


async def served(reply: Reply) -> tuple[ChatChannel, asyncio.Task[None]]:
    web = ChatChannel("web")
    serving = asyncio.create_task(web.serve(Answers(reply)))
    await asyncio.sleep(0)
    return web, serving


def message(web: ChatChannel) -> InboundMessage:
    return InboundMessage(address=web.thread(MATHIS), sender=Sender("a1", "Mathis", MATHIS), text="Cherche")


async def test_its_pages_hear_nestor_write_and_the_tool_it_uses_until_it_is_stopped() -> None:
    """Nothing of the answer itself: its messages are read from the journal."""
    reply = Writing()
    web, serving = await served(reply)
    page = web.open(MATHIS, "a1")
    web.say(message(web))
    heard: list[object] = []

    async def until(news: object) -> None:
        while True:
            changed = page.changed()  # before reading: nothing told meanwhile is missed
            heard.extend(page.news())
            if heard[-1] == news:
                return
            await asyncio.wait_for(changed.wait(), 1)

    await until(Typing(True, Working("web_search")))
    await web.stop(MATHIS)
    await until(Typing(False))
    await web.close()
    await serving

    assert heard == [Typing(False), Typing(True), Typing(True, Working("web_search")), Typing(False)]


async def test_a_page_that_cannot_keep_up_is_closed_and_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nestor.modules.channels.chat, "PAGE_NEWS", 3)
    web, serving = await served(Writing())
    slow, other = web.open(MATHIS, "a1"), web.open(MATHIS, "a1")
    assert slow.news() == other.news() == [Typing(False)], "how the thread stands, first"
    for _ in range(3):
        web.seen(MATHIS, "a1", 1, 0)
    other.news()  # read
    web.seen(MATHIS, "a1", 2, 0)
    assert (slow.overflowed, slow.closed, web.page(slow.id)) == (True, True, None)
    assert (other.closed, other.news()) == (False, [ThreadSeen(2, 0)])
    await web.close()
    await serving


async def test_how_far_it_was_read_reaches_the_pages_of_that_account_only() -> None:
    web, serving = await served(Writing())
    mine, theirs = web.open(MATHIS, "a1"), web.open(MATHIS, "a2")
    mine.news(), theirs.news()

    web.seen(MATHIS, "a1", 7, 2)

    assert (mine.news(), theirs.news()) == ([ThreadSeen(7, 2)], [])
    await web.close()
    await serving
