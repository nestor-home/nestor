"""The web: Nestor's own written channel, served by pages (the admin's). Each person signed in has one thread with
Nestor, for good (`<channel>:<person>`), as on a messaging app; the core still bounds its conversations by silence.

A page hands each message over (`say`) and is answered at once: the answer is written in the background, whatever
becomes of the page. As on a messaging app, nothing of an answer shows before it is sent: every page a person has open
(`open`: their computer, their phone) hears that their message was taken, then that Nestor is writing (and the tool it
uses on the way), until it is done (`ThreadNews`); each message it sends is logged, and read from the journal. A page
that opens while Nestor writes hears it at once. What Nestor sends there unprompted (a reminder, a task's result) is
logged too, which is how `send` delivers it. Someone without `reach` is written to there (`Reach`).

A message that comes while an answer is being written is handed to the assistant all the same: the core decides what
becomes of the answer. A person reacts to a message of their thread with an emoji (`react`), and so may Nestor, to the
message it answers (its own tool, `Reacting`): both are logged, read from the journal as the messages are. Whether
someone is looking at their thread (`viewing`) is what their open pages say.
"""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from nestor.core import PersonId, ProviderError, new_id
from nestor.modules.channels.ports import Assistant, Channel, MessageEnd, Reply
from nestor.modules.channels.types import Address, Attachment, AttachmentKind, InboundMessage, Medium, Signal, Working

if TYPE_CHECKING:
    from nestor.modules.cognition.tools import ToolProvider

logger = logging.getLogger(__name__)

PAGE_NEWS = 1_000  # news a page holds before it is read; beyond, it is closed and opens again with what stands
TAKEN = 1_000  # ids of the messages last taken, so that one sent again is taken once


@dataclass(frozen=True, slots=True)
class FileSent:
    """A file a message carries, as a page shows it before it is logged."""

    kind: AttachmentKind
    media_type: str
    name: str | None


@dataclass(frozen=True, slots=True)
class Received:
    """A message was taken in the thread, under `id`; logged once its turn opens."""

    id: str
    text: str
    at: datetime
    files: tuple[FileSent, ...]


@dataclass(frozen=True, slots=True)
class Typing:
    """Whether Nestor is writing in the thread; `working`: the tool it began to use on the way, if any."""

    typing: bool
    working: Working | None = None


@dataclass(frozen=True, slots=True)
class ThreadSeen:
    """The thread was read up to `position`, on one of its pages: each page tells how far its own account read it."""

    position: int


type ThreadNews = Received | Typing | ThreadSeen


class Page:
    """A page that shows a person's thread, open on one of their devices: it hears the thread's news in order. It
    holds at most `PAGE_NEWS` unread; a page that cannot keep up is closed (`overflowed`) and opens again with what
    stands. `viewing`: the thread is in front of the person on it."""

    def __init__(self, person: PersonId, account: str, on_close: Callable[["Page"], None]) -> None:
        self.id, self.person, self.account = new_id(), person, account
        self.viewing = False
        self.overflowed = self.closed = False
        self._news: list[ThreadNews] = []
        self._changed = asyncio.Event()
        self._on_close = on_close

    def news(self) -> list[ThreadNews]:
        """What it has not read yet, in order; read once."""
        news, self._news = self._news, []
        return news

    async def changed(self) -> None:
        """Until there is news, or it is closed."""
        if not (self._news or self.closed):
            await self._changed.wait()

    def tell(self, news: ThreadNews) -> None:
        if self.closed:
            return
        if len(self._news) >= PAGE_NEWS:
            self.overflowed = True
            self.close()
            return
        self._news.append(news)
        self._wake()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._on_close(self)
            self._wake()

    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()


class _Answer:
    """An answer being written in a thread, to the message `received`. Its pages hear only that it is being written
    (and the tool it uses); each message it completes is logged, and read from the journal."""

    def __init__(self, reply: Reply, received: Received, thread: "_Thread") -> None:
        self.reply, self.received, self.thread = reply, received, thread
        self.working: Working | None = None
        self._sent: list[str] = []  # the messages it completed, which the pages show
        self._writing = ""
        self._stopped = False
        self.task = asyncio.create_task(self._run(), name="chat: answer")

    async def stop(self) -> None:
        """Stop writing (asked, or the channel closing): the messages already sent stay, the one being written is
        abandoned; the assistant stops working on it."""
        if not self.task.done():
            self._stopped = True
            await self.reply.interrupt(" ".join(self._sent))
        self.task.cancel()
        await asyncio.wait({self.task})

    async def _run(self) -> None:
        try:
            async for part in self.reply:
                if self._stopped:
                    break
                if isinstance(part, MessageEnd):
                    self._sent.append(self._writing.strip())
                    self._writing = ""
                elif isinstance(part, Working):
                    self.working = part
                    self.thread.typing()
                elif isinstance(part, str):
                    self._writing += part
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("chat: the assistant failed to answer")
        finally:
            self.thread.ended(self)


@dataclass(slots=True)
class _Thread:
    """A person's thread: the answers being written in it, and the pages that show it."""

    answers: list[_Answer] = field(default_factory=list)
    pages: list[Page] = field(default_factory=list)

    @property
    def state(self) -> Typing:
        """Whether Nestor is writing, and the tool the newest answer uses."""
        return Typing(True, self.answers[-1].working) if self.answers else Typing(False)

    def tell(self, news: ThreadNews) -> None:
        for page in list(self.pages):
            page.tell(news)

    def typing(self) -> None:
        self.tell(self.state)

    def ended(self, answer: _Answer) -> None:
        if answer in self.answers:
            self.answers.remove(answer)
        self.typing()


class ChatChannel(Channel):
    """The web pages serve (the admin's): the page signs people in, so each message names its person
    (`Sender.person`) and nobody needs an account on another channel. An answer to a voice message goes back as one;
    the page shows or plays it, and every other file (a picture, a document, an audio file), from the journal."""

    name = "chat"
    sends = frozenset(AttachmentKind)  # the page reads every file from the journal
    signals = frozenset({Signal.FAILED})

    def __init__(self, channel_id: str, *, conversation_ends_after_s: float | None = None) -> None:
        super().__init__(channel_id, conversation_ends_after_s=conversation_ends_after_s)
        self._assistant: Assistant | None = None
        self._threads: dict[PersonId, _Thread] = {}
        self._pages: dict[str, Page] = {}
        self._taken: OrderedDict[str, None] = OrderedDict()
        self._closing = asyncio.Event()

    def thread(self, person: PersonId) -> Address:
        """The address of `person`'s thread."""
        return Address(self.channel_id, person)

    def person(self, address: Address) -> PersonId | None:
        """Whose thread `address` is, when it is one of this channel's."""
        return PersonId(address.conversation) if address.channel == self.channel_id else None

    def say(self, message: InboundMessage) -> bool:
        """Hand `message` to the assistant, in the thread of its person; its answer is written in the background, the
        thread's pages hear that it is. A message whose id was taken already is not taken twice: `False`. Raises
        `ProviderError` when the channel is not served."""
        if self._assistant is None or self._closing.is_set():
            raise ProviderError(self.name, "the chat is not served", transient=True)
        person = self.person(message.address)
        if person is None or message.id in self._taken:
            return False
        self._taken[message.id] = None
        if len(self._taken) > TAKEN:
            self._taken.popitem(last=False)
        thread = self._thread(person)
        files = tuple(FileSent(a.kind, a.media_type, a.name) for a in message.attachments)
        received = Received(message.id, message.text, message.at, files)
        thread.tell(received)
        thread.answers.append(_Answer(self._assistant.respond(message), received, thread))
        thread.typing()
        return True

    async def react(self, person: PersonId, message: str, emoji: str | None) -> None:
        """`person` reacted to the message `message` of their thread with `emoji` (`None`: took their reaction away).
        Raises `ProviderError` when the channel is not served."""
        if self._assistant is None or self._closing.is_set():
            raise ProviderError(self.name, "the chat is not served", transient=True)
        await self._assistant.react(self.thread(person), message, emoji, person)

    def tool_providers(self) -> "Sequence[ToolProvider]":
        """`react`: Nestor reacts to the message it answers, as the person does."""
        from nestor.modules.channels.reacting import Reacting  # the tools import the channels' types

        return (Reacting(self._reacted),)

    async def _reacted(self, address: Address, message: str, emoji: str) -> None:
        if self._assistant is None:
            raise ProviderError(self.name, "the chat is not served", transient=True)
        await self._assistant.react(address, message, emoji, None)

    def taken(self, message_id: str) -> bool:
        """Whether a message under this id was taken since the channel started."""
        return message_id in self._taken

    async def stop(self, person: PersonId) -> None:
        """Stop what is being written in `person`'s thread: the messages already sent stay."""
        thread = self._threads.get(person)
        if thread is not None:
            await asyncio.gather(*(answer.stop() for answer in list(thread.answers)))

    def open(self, person: PersonId, account: str) -> Page:
        """A page of `account` that shows `person`'s thread: it hears first how the thread stands (the messages taken
        whose answer is being written, whether Nestor writes), then everything as it happens, until it is closed."""
        thread = self._thread(person)
        page = Page(person, account, self._closed)
        for answer in thread.answers:
            page.tell(answer.received)
        page.tell(thread.state)
        thread.pages.append(page)
        self._pages[page.id] = page
        return page

    def page(self, page_id: str) -> Page | None:
        return self._pages.get(page_id)

    def seen(self, person: PersonId, position: int) -> None:
        """`person`'s thread was read up to `position` on one of its pages: the others hear it."""
        if (thread := self._threads.get(person)) is not None:
            thread.tell(ThreadSeen(position))

    def viewing(self, person: PersonId) -> bool:
        """Whether one of `person`'s pages has their thread in front of them."""
        thread = self._threads.get(person)
        return thread is not None and any(page.viewing for page in thread.pages)

    def _thread(self, person: PersonId) -> _Thread:
        return self._threads.setdefault(person, _Thread())

    def _closed(self, page: Page) -> None:
        self._pages.pop(page.id, None)
        thread = self._threads.get(page.person)
        if thread is not None and page in thread.pages:
            thread.pages.remove(page)

    async def serve(self, assistant: Assistant) -> None:
        self._assistant = assistant
        await self._closing.wait()

    async def send(
        self, to: Address, text: str, medium: Medium, attachments: tuple[Attachment, ...], *, listen: bool = False
    ) -> None:
        self.check_serves(to, medium)
        if self._closing.is_set():
            raise ProviderError(self.name, "the channel is closed", transient=False)
        # delivered by being logged, files included: the thread is read from the journal

    async def close(self) -> None:
        self._closing.set()
        answers = [answer for thread in self._threads.values() for answer in thread.answers]
        await asyncio.gather(*(answer.stop() for answer in answers))
        for page in list(self._pages.values()):
            page.close()
