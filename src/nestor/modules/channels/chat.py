"""The web: Nestor's own written channel, served by pages (the admin's). Each person signed in has one thread with
Nestor, for good (`<channel>:<person>`), as on a messaging app; the core still bounds its conversations by silence.

A page hands each message over (`say`): the assistant logs it at once, under the id the page gave it (once, however
often it is sent), and writes the answer in the background, whatever becomes of the page. As on
a messaging app, nothing of an answer shows before it is sent: every page a person has open (`open`: their computer,
their phone) hears that Nestor is writing (and the tool it uses on the way), until it is done (`ThreadNews`); their
messages and each message Nestor sends are logged, and read from the journal. A page that opens while Nestor writes
hears it at once. What Nestor sends there unprompted (a reminder, a task's result) is logged too, which is how `send`
delivers it. Someone without `reach` is written to there (`Reach`).

A message that comes while an answer is being written is handed to the assistant all the same: it takes over (the
core decides what becomes of the answer); stopping (`stop`) does the same without a new message. A person reacts to a
message of their thread with an emoji (`reacted`), and so may Nestor, to the message it answers (`react`): both are
kept by the assistant, and read from the journal as the messages are. Whether someone is looking at their thread
(`viewing`) is what their open pages say.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

from nestor.core import PersonId, ProviderError, new_id
from nestor.modules.channels.ports import Assistant, Channel, Reply
from nestor.modules.channels.types import Address, Attachment, AttachmentKind, InboundMessage, Medium, Signal, Working

logger = logging.getLogger(__name__)

PAGE_NEWS = 1_000  # news a page holds before it is read; beyond, it is closed and opens again with what stands
# a page that has the thread in front of the person says it again within this, or no longer counts: a page frozen in
# the background (a phone asleep) cannot say it stopped, and its connection may look open for a long while
VIEWING_S = 45.0


@dataclass(frozen=True, slots=True)
class Typing:
    """Whether Nestor is writing in the thread; `working`: the tool it began to use on the way, if any."""

    typing: bool
    working: Working | None = None


@dataclass(frozen=True, slots=True)
class ThreadSeen:
    """The page's account read the thread up to `position` (on another of its pages, maybe): `unread` of Nestor's
    messages came after it."""

    position: int
    unread: int


type ThreadNews = Typing | ThreadSeen


class Page:
    """A page that shows a person's thread, open on one of their devices: it hears the thread's news in order. It
    holds at most `PAGE_NEWS` unread; a page that cannot keep up is closed (`overflowed`) and opens again with what
    stands. `viewing`: the thread is in front of the person on it, as it said within `VIEWING_S` (`view`)."""

    def __init__(self, person: PersonId, account: str, on_close: Callable[["Page"], None]) -> None:
        self.id, self.person, self.account = new_id(), person, account
        self._viewing_until = 0.0  # on the monotonic clock
        self.overflowed = self.closed = False
        self._news: list[ThreadNews] = []
        self._changed = asyncio.Event()
        self._on_close = on_close

    @property
    def viewing(self) -> bool:
        return not self.closed and monotonic() < self._viewing_until

    def view(self, viewing: bool) -> None:
        """The page says whether the thread is in front of the person: for `VIEWING_S`, unless it says it again."""
        self._viewing_until = monotonic() + VIEWING_S if viewing else 0.0

    def news(self) -> list[ThreadNews]:
        """What it has not read yet, in order; read once."""
        news, self._news = self._news, []
        return news

    def changed(self) -> asyncio.Event:
        """Set once there is news, or it is closed: taken before reading `news`, it misses nothing told meanwhile."""
        return self._changed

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
    """An answer being written in a thread: its pages hear only that it is being written, and the tool it uses."""

    def __init__(self, reply: Reply, thread: "_Thread") -> None:
        self.reply, self.thread = reply, thread
        self.working: Working | None = None
        self.task = asyncio.create_task(self._run(), name="chat: answer")

    async def _run(self) -> None:
        try:
            async for part in self.reply:
                if isinstance(part, Working):
                    self.working = part
                    self.thread.typing()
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

    def tell(self, news: ThreadNews, *, account: str | None = None) -> None:
        """Tell its pages `news`; those of `account` only, when given."""
        for page in list(self.pages):
            if account is None or page.account == account:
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
    reacts = True

    def __init__(self, channel_id: str, *, conversation_ends_after_s: float | None = None) -> None:
        super().__init__(channel_id, conversation_ends_after_s=conversation_ends_after_s)
        self._assistant: Assistant | None = None
        self._threads: dict[PersonId, _Thread] = {}
        self._pages: dict[str, Page] = {}
        self._closing = asyncio.Event()

    def thread(self, person: PersonId) -> Address:
        """The address of `person`'s thread."""
        return Address(self.channel_id, person)

    def person(self, address: Address) -> PersonId | None:
        """Whose thread `address` is, when it is one of this channel's."""
        return PersonId(address.conversation) if address.channel == self.channel_id else None

    def say(self, message: InboundMessage) -> None:
        """Hand `message` to the assistant, in the thread of its person: the assistant takes it (once, by its id) and
        its answer is written in the background, the thread's pages hearing that it is. Raises `ProviderError` when
        the channel is not served."""
        person = self.person(message.address)
        if person is None:
            return
        thread = self._thread(person)
        thread.answers.append(_Answer(self._served().respond(message), thread))
        thread.typing()

    async def reacted(self, person: PersonId, message: str, emoji: str | None) -> None:
        """`person` reacted to the message `message` of their thread with `emoji` (`None`: took their reaction away).
        Raises `ProviderError` when the channel is not served."""
        await self._reacted(self.thread(person), message, emoji, person)

    async def react(self, to: Address, message: str, emoji: str) -> None:
        await self._reacted(to, message, emoji, None)

    async def _reacted(self, to: Address, message: str, emoji: str | None, person: PersonId | None) -> None:
        """Shown by being kept: the thread is read from the journal."""
        await self._served().react(to, message, emoji, person)

    async def stop(self, person: PersonId) -> None:
        """Stop what is being written in `person`'s thread: the messages already sent stay."""
        thread = self._threads.get(person)
        if thread is not None:
            await asyncio.gather(*(answer.reply.interrupt("") for answer in list(thread.answers)))

    def open(self, person: PersonId, account: str) -> Page:
        """A page of `account` that shows `person`'s thread: it hears first whether Nestor writes, then everything as
        it happens, until it is closed."""
        thread = self._thread(person)
        page = Page(person, account, self._closed)
        page.tell(thread.state)
        thread.pages.append(page)
        self._pages[page.id] = page
        return page

    def page(self, page_id: str) -> Page | None:
        return self._pages.get(page_id)

    def seen(self, person: PersonId, account: str, position: int, unread: int) -> None:
        """`account` read `person`'s thread up to `position`, `unread` of Nestor's messages after it: its pages hear
        it."""
        if (thread := self._threads.get(person)) is not None:
            thread.tell(ThreadSeen(position, unread), account=account)

    def viewing(self, person: PersonId) -> bool:
        """Whether one of `person`'s pages has their thread in front of them."""
        thread = self._threads.get(person)
        return thread is not None and any(page.viewing for page in thread.pages)

    def _served(self) -> Assistant:
        if self._assistant is None or self._closing.is_set():
            raise ProviderError(self.name, "the chat is not served", transient=True)
        return self._assistant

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
        answers = [answer.task for thread in self._threads.values() for answer in thread.answers]
        for task in answers:  # whoever reads a reply going away stops it
            task.cancel()
        if answers:
            await asyncio.wait(answers)
        for page in list(self._pages.values()):
            page.close()
