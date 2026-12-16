"""The web: Nestor's own written channel, served by a page (the admin's). Each person signed in has one thread with
Nestor, for good (`<channel>:<person>`), as on a messaging app; the core still bounds its conversations by silence.

The page hands each message over (`say`) and streams the answer as it is written, with each tool the assistant begins
to use on the way (`Working`); one the assistant could not write ends as failed (`Signal.FAILED`), which the page
shows. That the message was heard needs no signal: the page shows it
waits from the moment it sends. The answer goes on when the page is left, and a page that comes back follows it again
(`following`). The thread is read from the journal: what Nestor sends there unprompted (a reminder, a task's result) is
logged, which is how `send` delivers it. Someone without `reach` is written to there (`Reach`).
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from nestor.core import ContractError, PersonId, ProviderError
from nestor.modules.channels.ports import Assistant, Channel, MessageEnd, Reply
from nestor.modules.channels.types import Address, Attachment, AttachmentKind, InboundMessage, Medium, Signal, Working

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Written:
    """Words of the message being written."""

    text: str


@dataclass(frozen=True, slots=True)
class Ended:
    """The message is complete; `last`: no other follows in this answer; `answer`: the id it is logged under."""

    last: bool
    answer: str | None = None


@dataclass(frozen=True, slots=True)
class Failed:
    """The answer broke off: the assistant could not write it, or finish it."""


type Part = Written | Ended | Failed | Working  # `Working`: a tool the assistant began to use, between two messages


class LiveAnswer:
    """An answer being written in a thread, to the message `said` (its id, which its turn is logged under). Every page
    that follows it gets all its parts from the start, then each new one, until it is over."""

    def __init__(self, reply: Reply, over: Callable[["LiveAnswer"], None], *, said: str) -> None:
        self._reply, self._on_over, self.said = reply, over, said
        self._parts: list[Part] = []
        self._changed = asyncio.Event()
        self._over = False
        self._stopped = False  # once stopped, nothing more reaches the page: what it has is what is kept
        self._task = asyncio.create_task(self._run())

    @property
    def over(self) -> bool:
        return self._over

    async def parts(self) -> AsyncIterator[Part]:
        sent = 0
        while True:
            changed = self._changed
            while sent < len(self._parts):
                yield self._parts[sent]
                sent += 1
            if self._over:
                return
            await changed.wait()

    async def stop(self) -> None:
        """Stop writing (asked, or the channel closing): what was written so far reached the page, and stays as it
        is; the assistant stops working on it."""
        if not self._over:
            self._stopped = True
            await self._reply.interrupt(self._shown())
        self._task.cancel()
        await asyncio.wait({self._task})

    def _shown(self) -> str:
        """What the page received, as a voice would have said it: its messages one after the other, a space
        between two (`Reply.speech`), so that each logged message is counted whole."""
        shown, ended = "", False
        for part in self._parts:
            if isinstance(part, Ended):
                ended = bool(shown)
            elif isinstance(part, Written):
                if ended and not shown[-1:].isspace() and not part.text[:1].isspace():
                    shown += " "
                shown, ended = shown + part.text, False
        return shown

    async def _run(self) -> None:
        try:
            async for part in self._reply:
                if part is Signal.FAILED:
                    self._add(Failed())
                elif isinstance(part, MessageEnd):
                    self._add(Ended(part.last, part.answer))
                elif isinstance(part, Working):
                    self._add(part)
                elif isinstance(part, str):
                    self._add(Written(part))
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("chat: the assistant failed to answer")
            self._add(Failed())
        finally:
            self._over = True
            self._wake()
            self._on_over(self)

    def _add(self, part: Part) -> None:
        if self._stopped:
            return
        self._parts.append(part)
        self._wake()

    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()


class ChatBusy(ContractError):
    """A message reached a thread whose answer is still being written."""


class ChatChannel(Channel):
    """The web a page serves (the admin's): the page signs people in, so each message names its person
    (`Sender.person`) and nobody needs an account on another channel. An answer to a voice message goes back as one;
    the page shows or plays it, and every other file (a picture, a document, an audio file), from the journal."""

    name = "chat"
    sends = frozenset(AttachmentKind)  # the page reads every file from the journal
    signals = frozenset({Signal.FAILED})

    def __init__(self, channel_id: str, *, conversation_ends_after_s: float | None = None) -> None:
        super().__init__(channel_id, conversation_ends_after_s=conversation_ends_after_s)
        self._assistant: Assistant | None = None
        self._live: dict[Address, LiveAnswer] = {}
        self._closing = asyncio.Event()

    def thread(self, person: PersonId) -> Address:
        """The address of `person`'s thread."""
        return Address(self.channel_id, person)

    def person(self, address: Address) -> PersonId | None:
        """Whose thread `address` is, when it is one of this channel's."""
        return PersonId(address.conversation) if address.channel == self.channel_id else None

    def say(self, message: InboundMessage) -> LiveAnswer:
        """Hand `message` to the assistant; its answer is written in the background. Raises `ChatBusy` while the
        thread's previous answer is still being written, `ProviderError` when the channel is not served."""
        if self._assistant is None or self._closing.is_set():
            raise ProviderError(self.name, "the chat is not served", transient=True)
        if message.address in self._live:
            raise ChatBusy(f"{message.address} is still answering")
        reply = self._assistant.respond(message)
        live = self._live[message.address] = LiveAnswer(reply, self._forget(message.address), said=message.id)
        return live

    def following(self, address: Address) -> LiveAnswer | None:
        """The answer being written in a thread, if any."""
        return self._live.get(address)

    def _forget(self, address: Address) -> Callable[[LiveAnswer], None]:
        def over(live: LiveAnswer) -> None:
            if self._live.get(address) is live:
                del self._live[address]

        return over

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
        live, self._live = self._live, {}
        await asyncio.gather(*(answer.stop() for answer in live.values()))
