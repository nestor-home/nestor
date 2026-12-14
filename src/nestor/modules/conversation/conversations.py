"""Conversations: the turns of one session that follow each other closely, counted as Home Assistant's
Assist counts them.

A conversation id is minted with the first turn and kept while turns keep coming: one that comes after
a longer silence than its medium allows opens a new conversation: 5 minutes when spoken, as Assist;
hours when written, as a messaging thread (a channel may set its own, `conversation_ends_after_s`). A
device people both type on and talk to keeps one conversation: a typed follow-up to a spoken question
stays in it while the written silence allows. A session (`telegram:42`, `satellites:salon`) is where people
talk; a conversation is one exchange there, never merged across channels, and it bounds what the agent
replays to the model, as Assist's chat log does. What must outlive it belongs in memories.

The open conversation of each session is rebuilt from the journal on first use, so a restart keeps
it while it lasts.

This module is the only one that writes a conversation and reads it back, always in the journal: a `Turn` writes
what happens in one turn (what opened it, the answers, a cut, a fallback), `history` reads a conversation as the
model sees it. It is also where turns wait for each other: one at a time per session (`free`).
"""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nestor.core import Event, PersonId, SessionId, new_id, utc_now
from nestor.modules.channels import Address, AttachmentKind, Exchange, Medium
from nestor.modules.cognition.model import Message, reads_whole
from nestor.modules.cognition.tools import ToolCompleted
from nestor.modules.conversation.events import (
    AnswerAttached,
    AnswerCut,
    AnswerFailed,
    AnswerWithheld,
    AssistantTurn,
    HandledAtHome,
    NotificationTurn,
    PassedByHome,
    UserTurn,
)
from nestor.modules.conversation.history import (
    HISTORY_EVENTS,
    IMAGE_BYTES,
    Names,
    Shown,
    addressed,
    in_conversation,
    seen_attached,
    to_messages,
)
from nestor.modules.conversation.types import Attached, LocalAnswer, Mentioned, Notification, Passed
from nestor.modules.identity import Speaker
from nestor.modules.journal import Journal

SOURCE = "agent"
TOLD = 3  # the last answers of a thread read back before its next notification is answered
SAID_LOOKBACK = 20  # the latest turns of a session looked through for what one person said last
ELSEWHERE = 5  # the other open conversations a turn is told of
ONGOING_LOOKBACK = 200  # the latest turns of all sessions looked through for them
IMAGES = 4  # the last images of a conversation a model that sees them looks at again, every turn
DOCUMENT_BYTES = 10_000_000  # a document larger than this is read as text, never sent whole
DOCUMENTS = 2  # the last documents of a conversation a model that reads them whole reads again, every turn
# what the files of one request may weigh: 20 MB once in base64, Gemini's limit for a request (Anthropic's is 32 MB)
SHOWN_BYTES = 15_000_000
_HELD: ContextVar[frozenset[SessionId]] = ContextVar("held", default=frozenset())  # sessions this task's turn holds


class Turn:
    """One turn of a conversation, opened by a person's message or a notification: what is written in it goes
    through here, in the order it happened."""

    def __init__(self, conversations: "Conversations", address: Address, exchange: Exchange) -> None:
        self._conversations, self.address, self.exchange = conversations, address, exchange
        self._journal = conversations.journal

    async def said(
        self,
        text: str,
        medium: Medium,
        speaker: Speaker,
        attachments: tuple[Attached, ...] = (),
        mentions: tuple[Mentioned, ...] = (),
    ) -> UserTurn:
        """A person opened the turn."""
        return await self._publish(
            UserTurn(
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                text=text,
                medium=medium,
                speaker=speaker,
                exchange=self.exchange,
                attachments=attachments,
                mentions=mentions,
            )
        )

    async def notified(self, notification: Notification, person: PersonId | None) -> NotificationTurn:
        """Nestor opened the turn with a notification for `person`."""
        return await self._publish(
            NotificationTurn(
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                text=notification.text,
                about=notification.about,
                exchange=self.exchange,
                person=person,
                thread=notification.thread,
                seen=notification.seen,
            )
        )

    async def answered(self, text: str, *, interrupted: bool = False) -> AssistantTurn:
        return await self._publish(
            AssistantTurn(
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                text=text,
                interrupted=interrupted,
                exchange=self.exchange,
            )
        )

    async def at_home(self, local: LocalAnswer) -> HandledAtHome:
        """The home system's own assistant did the action the words ask, or tried to."""
        return await self._publish(
            HandledAtHome(
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                outcome=local.outcome,
                speech=local.speech,
                done=local.done,
                exchange=self.exchange,
            )
        )

    async def passed_by_home(self, reason: Passed) -> PassedByHome:
        """The home system's own assistant left the words to the model."""
        return await self._publish(
            PassedByHome(
                source=SOURCE, session=self.address.session, address=self.address, reason=reason, exchange=self.exchange
            )
        )

    async def withheld(self, reason: str) -> AnswerWithheld:
        """The assistant kept silent: what opened the turn was not said to it."""
        return await self._publish(
            AnswerWithheld(
                source=SOURCE, session=self.address.session, address=self.address, reason=reason, exchange=self.exchange
            )
        )

    async def cut(self, answer: AssistantTurn, heard: str) -> AnswerCut:
        """The person cut in while `answer` was spoken: only `heard` reached them."""
        return await self._publish(
            AnswerCut(
                source=SOURCE, session=self.address.session, answer=answer.id, heard=heard, exchange=self.exchange
            )
        )

    async def attached(self, answer: AssistantTurn, files: tuple[Attached, ...]) -> AnswerAttached:
        """`files` went out with `answer`: its recording, what tools made for it."""
        return await self._publish(
            AnswerAttached(
                source=SOURCE, session=self.address.session, answer=answer.id, files=files, exchange=self.exchange
            )
        )

    async def failed(self, reason: str) -> AnswerFailed:
        """No model could answer: `reason`, what the last one said of it."""
        return await self._publish(
            AnswerFailed(
                source=SOURCE, session=self.address.session, address=self.address, reason=reason, exchange=self.exchange
            )
        )

    def end(self) -> None:
        """The turn is over (its answer was written or cut): the conversation's silence starts now."""
        self._conversations.ended(self.exchange, self.address)

    async def _publish[E: Event](self, event: E) -> E:
        await self._journal.publish(event)
        return event


@dataclass(frozen=True, slots=True)
class Ongoing:
    """A conversation still open in a session: where, the medium of its latest turn a person opened (written when only
    Nestor spoke), who spoke or was told in it (`None` for whoever nobody knew), and when its last turn was."""

    address: Address
    medium: Medium
    people: tuple[PersonId | None, ...]
    last: datetime


@dataclass(slots=True)
class _Seen:
    """A session's latest conversation, as `Conversations.ongoing` reads it back."""

    conversation: str
    last: datetime
    people: dict[PersonId | None, None] = field(default_factory=dict)  # in order, once each
    medium: Medium | None = None  # of its latest turn a person opened


@dataclass(slots=True)
class _Queue:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0  # holding it or waiting for it


@dataclass(frozen=True, slots=True)
class _Open:
    id: str
    last: datetime  # the latest turn


class Conversations:
    def __init__(
        self,
        journal: Journal,
        *,
        ends_after_s: Callable[[Address, Medium], float],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """`ends_after_s` gives the silence after which a turn at this address, through this medium,
        opens a new conversation."""
        self.journal = journal
        self._ends_after_s = ends_after_s
        self._clock = clock
        self._open: dict[SessionId, _Open] = {}
        self._loaded: set[SessionId] = set()
        self._queues: dict[SessionId, _Queue] = {}

    @contextlib.asynccontextmanager
    async def free(self, address: Address) -> AsyncGenerator[None]:
        """Wait for the session's turn in progress to end, then hold the session until this one ends: one turn at a
        time, in the order they came (two typed messages, a notification that waits for the answer being written).
        What the turn starts (its tools, a confirmation written to the same place) holds it too."""
        session = address.session
        if session in _HELD.get():
            yield
            return
        queue = self._queues.setdefault(session, _Queue())
        queue.users += 1
        try:
            async with queue.lock:
                held = _HELD.set(_HELD.get() | {session})
                try:
                    yield
                finally:
                    _HELD.reset(held)
        finally:
            queue.users -= 1
            if not queue.users:
                del self._queues[session]

    async def turn(self, address: Address, medium: Medium) -> Turn:
        """A new turn in this session: in its open conversation, or in a new one when the last turn is
        too old. Nothing awaits between the decision and its record, so two turns starting together
        land in the same conversation."""
        session = address.session
        await self._load(session)
        now = self._clock()
        current = self._live(address, medium, now)
        conversation = current.id if current else new_id()
        self._open[session] = _Open(conversation, now)
        return Turn(self, address, Exchange(conversation_id=conversation, turn_id=new_id()))

    async def history(
        self,
        address: Address,
        conversation: str | None,
        *,
        max_events: int = 60,
        names: Names | None = None,
        look: Callable[[Sequence[Attached]], Awaitable[Shown]] | None = None,
        sees: bool = False,
        reads: frozenset[str] = frozenset(),
        document_pages: int | None = None,
    ) -> tuple[Message, ...]:
        """A conversation's last turns as the model reads them, whatever process held them (restarts included);
        nothing without one. Earlier conversations of the session are not replayed, as in Assist.

        `look` gives the files a model looks at itself (`to_show`): the others are mentioned only, a document read as
        text then."""
        if conversation is None:
            return ()
        events = await self.journal.history(
            *HISTORY_EVENTS, session=address.session, newest_first=True, limit=max_events
        )
        events = addressed(in_conversation(reversed(events), conversation))
        sent = [a for e in events for a in _files(e)]
        wanted = to_show(sent, sees, reads, document_pages)
        shown = await look(wanted) if look is not None and wanted else {}
        return to_messages(events, names=names, shown=shown, sees=sees)

    async def last_said(self, address: Address, conversation: str | None, person: PersonId) -> UserTurn | None:
        """What `person` said last in `conversation`, if anything: how they speak there now (others may share it)."""
        if conversation is None:
            return None
        latest = await self.journal.history(UserTurn, session=address.session, newest_first=True, limit=SAID_LOOKBACK)
        for said in latest:
            if said.exchange is None or said.exchange.conversation_id != conversation:
                return None  # an earlier conversation: nothing said in this one
            if said.person == person:
                return said
        return None

    async def opened(self, address: Address, conversation: str | None, *, limit: int) -> list[str]:
        """The words that opened the latest turns of `conversation`, at most `limit`, oldest first: a person's, the
        text of a notification of Nestor's. What a turn looks things up with, so that a follow-up keeps its subject."""
        if conversation is None:
            return []
        latest = await self.journal.history(
            UserTurn, NotificationTurn, AnswerWithheld, session=address.session, newest_first=True, limit=2 * limit
        )
        opening = (e for e in addressed(reversed(latest)) if isinstance(e, UserTurn | NotificationTurn))
        return [e.text for e in opening if e.exchange.conversation_id == conversation and e.text.strip()][-limit:]

    async def ongoing(self, *, besides: Address, limit: int = ELSEWHERE) -> list[Ongoing]:
        """The conversations still open in the other sessions, the most recent first, at most `limit`: what Nestor is
        doing elsewhere. Open: its last turn is more recent than the silence that ends a conversation there, through
        the medium people last spoke in it (written when only Nestor did)."""
        now = self._clock()
        latest = await self.journal.history(
            UserTurn, NotificationTurn, AssistantTurn, newest_first=True, limit=ONGOING_LOOKBACK
        )
        found: dict[Address, _Seen] = {}  # each session's latest conversation, the most recent first
        for event in latest:
            if event.exchange is None or event.address == besides:
                continue
            seen = found.setdefault(event.address, _Seen(event.exchange.conversation_id, event.at))
            if event.exchange.conversation_id != seen.conversation:  # an earlier conversation of the session
                continue
            if isinstance(event, UserTurn | NotificationTurn):
                seen.people[event.person] = None
            if isinstance(event, UserTurn) and seen.medium is None:
                seen.medium = event.medium
        still = []
        for address, seen in found.items():
            medium = seen.medium or Medium.WRITTEN
            if self._open_at(address, medium, seen.last, now):
                still.append(Ongoing(address, medium, tuple(seen.people), seen.last))
        return still[:limit]

    async def told(self, thread: str, *, limit: int = TOLD) -> list[AssistantTurn]:
        """What was answered to the last `limit` notifications of `thread`, oldest first, wherever they went: what the
        person already knows of it. A notification withheld left no answer."""
        notified = [e for e in await self.journal.history(NotificationTurn) if e.thread == thread][-limit:]
        if not notified:
            return []
        turns = {e.exchange for e in notified}
        answers = await self.journal.history(AssistantTurn, since=notified[0].at)
        return [a for a in answers if a.exchange in turns and a.text.strip()]

    def ended(self, exchange: Exchange, address: Address) -> None:
        """The turn is over (its reply was written): the conversation's silence starts now."""
        current = self._open.get(address.session)
        if current is not None and current.id == exchange.conversation_id:
            self._open[address.session] = _Open(current.id, self._clock())

    def over_after_s(self, address: Address) -> float:
        """The silence after which a conversation at this address is over whatever comes next: the longest
        its mediums allow (a spoken question may still get a typed follow-up)."""
        return max(self._ends_after_s(address, medium) for medium in Medium)

    async def current(self, address: Address, medium: Medium) -> str | None:
        """The session's open conversation for a turn through `medium`, without starting one; `None`
        when it has none."""
        await self._load(address.session)
        current = self._live(address, medium, self._clock())
        return current.id if current else None

    def _live(self, address: Address, medium: Medium, now: datetime) -> _Open | None:
        current = self._open.get(address.session)
        return current if current is not None and self._open_at(address, medium, current.last, now) else None

    def _open_at(self, address: Address, medium: Medium, last: datetime, now: datetime) -> bool:
        """Whether a conversation whose last turn was at `last` is still open `now`, for a turn through `medium`."""
        return now - last <= timedelta(seconds=self._ends_after_s(address, medium))

    async def _load(self, session: SessionId) -> None:
        if session in self._loaded:
            return
        latest = await self.journal.history(
            UserTurn, NotificationTurn, AssistantTurn, session=session, newest_first=True, limit=1
        )
        self._loaded.add(session)
        if latest and (exchange := latest[0].exchange) is not None:
            self._open.setdefault(session, _Open(exchange.conversation_id, latest[0].at))


def _files(event: Event) -> Sequence[Attached]:
    """The files that came into the conversation with `event`: a person's, and the pictures a tool gave the model."""
    match event:
        case UserTurn():
            return event.attachments
        case ToolCompleted() | NotificationTurn():
            return seen_attached(event.seen)
        case _:
            return ()


def to_show(
    sent: Sequence[Attached],
    sees: bool,
    reads: frozenset[str],
    pages: int | None,
) -> list[Attached]:
    """The files of a conversation a model looks at itself, the latest first: up to `IMAGES` images when it `sees`, up
    to `DOCUMENTS` documents it reads whole (of a type it `reads`, no longer than its `pages`), each small enough for
    providers (`IMAGE_BYTES`, `DOCUMENT_BYTES`), and together no more than `SHOWN_BYTES`, so that no request grows
    past what they take."""
    left = {AttachmentKind.IMAGE: IMAGES if sees else 0, AttachmentKind.FILE: DOCUMENTS}
    largest = {AttachmentKind.IMAGE: IMAGE_BYTES, AttachmentKind.FILE: DOCUMENT_BYTES}
    budget, wanted = SHOWN_BYTES, []
    for attached in reversed(sent):
        kind, size = attached.kind, attached.blob.size
        counted = attached.read.pages if attached.read else None
        if kind is AttachmentKind.FILE and not reads_whole(reads, pages, attached.blob.media_type, counted):
            continue
        if left.get(kind, 0) and size <= min(largest[kind], budget):
            left[kind] -= 1
            budget -= size
            wanted.append(attached)
    return wanted
