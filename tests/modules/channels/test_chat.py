"""The web's thread, as its pages hear it: stopped, an answer keeps only the messages it sent, the one being written is
abandoned; a page that cannot keep up is closed rather than holding everything."""

import asyncio
from collections.abc import AsyncIterator

import pytest

import nestor.modules.channels.chat
from nestor.core import PersonId
from nestor.modules.channels import (
    Address,
    Assistant,
    ChatChannel,
    InboundMessage,
    MessageEnd,
    Received,
    Reply,
    Sender,
    ThreadSeen,
    Typing,
)

MATHIS = PersonId("mathis")


class Writing(Reply):
    """A message written in full, then a second one that never ends."""

    def __init__(self) -> None:
        self.heard: str | None = None

    async def __aiter__(self) -> AsyncIterator[str | MessageEnd]:
        yield "Je regarde."
        yield MessageEnd(last=False)
        yield "Voici"
        await asyncio.Event().wait()

    async def interrupt(self, heard: str) -> None:
        self.heard = heard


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


async def test_stopping_keeps_the_messages_sent_and_abandons_the_one_being_written() -> None:
    reply = Writing()
    web, serving = await served(reply)
    page = web.open(MATHIS, "a1")
    web.say(message(web))
    heard: list[object] = []
    while Typing(True) not in heard:
        await asyncio.wait_for(page.changed(), 1)
        heard += page.news()
    await asyncio.sleep(0.01)

    await web.stop(MATHIS)
    heard += page.news()
    await web.close()
    await serving

    assert reply.heard == "Je regarde.", "the message sent, nothing of the one being written"
    assert heard[-1] == Typing(False)


async def test_a_message_taken_once_is_not_taken_again_before_it_is_logged() -> None:
    web, serving = await served(Writing())
    page = web.open(MATHIS, "a1")
    sent = message(web)
    taken = [web.say(sent), web.say(sent)]
    heard = page.news()
    await web.close()
    await serving

    assert taken == [True, False]
    assert sum(isinstance(news, Received) for news in heard) == 1


async def test_a_page_that_cannot_keep_up_is_closed_and_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nestor.modules.channels.chat, "PAGE_NEWS", 3)
    web, serving = await served(Writing())
    slow, other = web.open(MATHIS, "a1"), web.open(MATHIS, "a1")
    assert slow.news() == other.news() == [Typing(False)], "how the thread stands, first"
    for _ in range(3):
        web.seen(MATHIS, 1)
    other.news()  # read
    web.seen(MATHIS, 2)
    assert (slow.overflowed, slow.closed, web.page(slow.id)) == (True, True, None)
    assert (other.closed, other.news()) == (False, [ThreadSeen(2)])
    await web.close()
    await serving
