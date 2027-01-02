"""Conversations: the turns of one session that follow each other closely, counted as Home Assistant's
Assist counts them.

A conversation id is minted with the first turn and kept while turns keep coming: one that comes after
a longer silence than its medium allows opens a new conversation: 5 minutes when spoken, as Assist;
hours when written, as a messaging thread (a channel may set its own, `conversation_ends_after_s`). A
device people both type on and talk to keeps one conversation: a typed follow-up to a spoken question
stays in it while the written silence allows. A session (`telegram:42`, `satellites:salon`) is where people
talk; a conversation is one exchange there, never merged across channels, and it bounds what the agent
replays to the model, as Assist's chat log does. What must outlive it belongs in memories.

The open conversation of each session is kept in memory as turns are written (who spoke or was told in it, the
medium people last spoke in, the language it is spoken in, when its last turn ended) and forgotten once it is over:
that is what a turn looks at to know where it belongs, in which language, and what Nestor is doing elsewhere, never the
whole journal. It is rebuilt from the journal on first use, so a restart keeps it while it lasts: the journal stays the
source.

This module is the only one that writes a conversation and reads it back, always in the journal: a `Turn` writes
what happens in one turn (what opened it, the answers, a cut, a fallback), `history` reads a conversation as the
model sees it, its start summed up once it grew long (`Compaction` writes that summary). It is also where answers wait
for each other: one at a time per session (`free`). A person's message is written as it comes, so a turn may open
while the answer before it goes on: their events mix in the journal, and reading it back sorts them by turn.
"""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nestor.core import Event, PersonId, SessionId, new_id, utc_now
from nestor.core.i18n import Locale
from nestor.modules.channels import LONGEST_SILENCE_S, Address, AttachmentKind, Exchange, Medium, Quoted
from nestor.modules.cognition.model import Message, reads_whole
from nestor.modules.cognition.tools import ToolCompleted
from nestor.modules.conversation.events import (
    AnswerAbandoned,
    AnswerCut,
    AnswerFailed,
    AnswerWithheld,
    AssistantTurn,
    ConversationCompacted,
    HandledAtHome,
    MessageReacted,
    NotificationTurn,
    PassedByHome,
    UserTurn,
)
from nestor.modules.conversation.history import (
    HISTORY_EVENTS,
    IMAGE_BYTES,
    HistoryEvent,
    Names,
    Shown,
    addressed,
    after,
    from_a_turn,
    in_conversation,
    seen_attached,
    summary_message,
    to_messages,
)
from nestor.modules.conversation.types import Attached, LocalAnswer, Mentioned, Notification, Passed
from nestor.modules.identity import Speaker
from nestor.modules.journal import Journal

SOURCE = "agent"
TOLD = 3  # the last answers of a thread read back before its next notification is answered
SAID_LOOKBACK = 20  # the latest turns of a session looked through for what one person said last
REACTIONS_LOOKBACK = 60  # the latest turns and reactions of a session looked through for those since its last turn
ELSEWHERE = 5  # the other open conversations a turn is told of
OPENINGS = 6  # the latest turns of a conversation whose opening words are kept: what a turn looks things up with
SWITCH_WORDS = 3  # a spoken turn in another of the household's languages this long or longer changes the conversation's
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
        self._private: str | None = None  # of the notification that opened it: what its answer may show

    async def said(
        self,
        text: str,
        medium: Medium,
        speaker: Speaker,
        attachments: tuple[Attached, ...] = (),
        mentions: tuple[Mentioned, ...] = (),
        language: Locale | None = None,
        message_id: str | None = None,
        *,
        replies_to: Quoted | None = None,
    ) -> UserTurn:
        """A person opened the turn, said in `language` as its transcription heard it; logged under `message_id`, the
        id of the message that opened it, when there is one (`InboundMessage.id`), answering `replies_to`."""
        return await self._publish(
            UserTurn(
                id=message_id or new_id(),
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                text=text,
                medium=medium,
                speaker=speaker,
                exchange=self.exchange,
                attachments=attachments,
                mentions=mentions,
                language=language,
                replies_to=replies_to,
            )
        )

    async def notified(self, notification: Notification, person: PersonId | None) -> NotificationTurn:
        """Nestor opened the turn with a notification for `person`: its answer carries what of it may show."""
        self._private = notification.private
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
                private=notification.private,
            )
        )

    async def answered(
        self, text: str, *, interrupted: bool = False, attachments: tuple[Attached, ...] = ()
    ) -> AssistantTurn:
        """Nestor answered, with the files that went with its message."""
        return await self._publish(
            AssistantTurn(
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                text=text,
                interrupted=interrupted,
                attachments=attachments,
                exchange=self.exchange,
                private=self._private,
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

    async def withheld(self, reason: str = "", *, checked: bool = False) -> AnswerWithheld:
        """The assistant kept silent: what opened the turn was not said to it (`checked`: so the addressed check
        found)."""
        return await self._publish(
            AnswerWithheld(
                source=SOURCE,
                session=self.address.session,
                address=self.address,
                reason=reason,
                checked=checked,
                exchange=self.exchange,
            )
        )

    async def cut(self, answer: AssistantTurn, heard: str) -> AnswerCut:
        """The person cut in while `answer` was spoken: only `heard` reached them."""
        return await self._publish(
            AnswerCut(
                source=SOURCE, session=self.address.session, answer=answer.id, heard=heard, exchange=self.exchange
            )
        )

    async def abandoned(self) -> AnswerAbandoned:
        """The answer stopped before it was over, written or spoken: what was being written is dropped, never given."""
        return await self._publish(
            AnswerAbandoned(source=SOURCE, session=self.address.session, address=self.address, exchange=self.exchange)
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
        self._conversations.wrote(event)
        return event


@dataclass(frozen=True, slots=True)
class Ongoing:
    """A conversation still open in a session: where, the medium of its latest turn a person opened (written when only
    Nestor spoke), who spoke or was told in it (`None` for whoever nobody knew), and when its last turn was."""

    address: Address
    medium: Medium
    people: tuple[PersonId | None, ...]
    last: datetime


@dataclass(frozen=True, slots=True)
class Reaction:
    """A person's reaction to a message (`MessageReacted`): the emoji, and the message's words when they are known,
    `mine` when it is one of the assistant's."""

    person: PersonId
    emoji: str
    text: str | None
    mine: bool


@dataclass(slots=True)
class _Queue:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0  # holding it or waiting for it


@dataclass(slots=True)
class _Open:
    """A session's latest conversation, as `Conversations` keeps it while it may go on."""

    id: str
    last: datetime  # when its latest turn began, or ended once it did
    people: dict[PersonId | None, None] = field(default_factory=dict)  # who spoke or was told in it, once each
    medium: Medium | None = None  # of its latest turn a person opened
    language: Locale | None = None  # the one it is spoken in, once a spoken turn changed it from the household's
    answered: tuple[str, str] | None = None  # what Nestor said last in it, as heard, with its answer's id
    # the words that opened its latest turns (`OPENINGS`), by turn, oldest first: a person's, a notification's
    opened: dict[str, str] = field(default_factory=dict)


class Conversations:
    def __init__(
        self,
        journal: Journal,
        *,
        ends_after_s: Callable[[Address, Medium], float],
        languages: tuple[Locale, ...] = (Locale("en"),),
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """`ends_after_s` gives the silence after which a turn at this address, through this medium,
        opens a new conversation; `languages`, what the household speaks, its own first."""
        self.journal = journal
        self._languages = languages
        self._ends_after_s = ends_after_s
        self._clock = clock
        self._open: dict[Address, _Open] = {}  # each session's latest conversation, until it is over
        self._loaded = False
        self._loading = asyncio.Lock()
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

    async def turn(self, address: Address, medium: Medium, *, turn_id: str | None = None) -> Turn:
        """A new turn in this session: in its open conversation, or in a new one when the last turn is
        too old. Nothing awaits between the decision and its record, so two turns starting together
        land in the same conversation. `turn_id`: the id it was given before it opened (a provisional reply's)."""
        await self._load()
        now = self._clock()
        current = self._live(address, medium, now)
        if current is None:
            current = self._open[address] = _Open(new_id(), now)
        else:
            current.last = now
        return Turn(self, address, Exchange(conversation_id=current.id, turn_id=turn_id or new_id()))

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
        then: Sequence[Attached] = (),
        besides: str | None = None,
    ) -> tuple[Message, ...]:
        """A conversation as the model reads it, whatever process held them (restarts included): the summary of its
        start once it grew long (`Compaction`), then its turns since, within the session's latest `max_events`;
        nothing without one. Earlier conversations of the session are not replayed, as in Assist.

        `look` gives the files a model looks at itself (`to_show`): the others are mentioned only, a document read as
        text then. `then`: the files of a message that comes after these turns; the latest, they are looked at first,
        and those of these turns make room for them. `besides`: the id of an event left out, that message when it is
        written already."""
        if conversation is None:
            return ()
        # that message, when it is among them, takes no room
        compacted, events = await self.since_summary(address, conversation, limit=max_events + (besides is not None))
        events = [e for e in events if e.id != besides]
        sent = [a for e in events for a in _files(e)]
        later = {a.blob.digest for a in then}
        wanted = [a for a in to_show([*sent, *then], sees, reads, document_pages) if a.blob.digest not in later]
        shown = await look(wanted) if look is not None and wanted else {}
        messages = to_messages(events, names=names, shown=shown, sees=sees)
        return (summary_message(compacted.summary), *messages) if compacted else messages

    async def since_summary(
        self, address: Address, conversation: str, *, limit: int
    ) -> tuple[ConversationCompacted | None, list[Event]]:
        """The latest summary of the start of `conversation` (`Compaction`), if any, and the events of the conversation
        it does not cover, among the session's latest `limit`: from the first that opens a turn, without the turns
        kept silent on. Without a summary, or with one that fell behind, the latest `limit` events are all there is."""
        summary, ours = await self._since(address, conversation, limit=limit)
        return summary, from_a_turn(addressed(ours))

    async def grew(self, address: Address, conversation: str, *, beyond: int) -> bool:
        """Whether `conversation` may hold more than `beyond` events since its latest summary, read in only that many:
        `False` means `since_summary` would find no more than `beyond`, before reading it all."""
        _, ours = await self._since(address, conversation, limit=beyond + 1)
        return len(ours) > beyond

    async def _since(
        self, address: Address, conversation: str, *, limit: int
    ) -> tuple[ConversationCompacted | None, list[HistoryEvent]]:
        events, compacted = await asyncio.gather(
            self.journal.history(*HISTORY_EVENTS, session=address.session, newest_first=True, limit=limit),
            self.journal.history(ConversationCompacted, session=address.session, newest_first=True, limit=1),
        )
        summary = next((c for c in compacted if c.conversation_id == conversation), None)
        return summary, after(in_conversation(reversed(events), conversation), summary.through if summary else None)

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

    async def last_answered(self, address: Address, conversation: str | None) -> str | None:
        """What Nestor said last in `conversation`, while it is the session's open one: what words heard there may
        answer."""
        await self._load()
        current = self._open.get(address)
        answered = current.answered if current is not None and current.id == conversation else None
        return answered[1] if answered and answered[1] else None

    async def opened(
        self, address: Address, conversation: str | None, *, limit: int, besides: str | None = None
    ) -> list[str]:
        """The words that opened the latest turns of `conversation`, while it is the session's open one, at most
        `limit`, oldest first, without turn `besides`: a person's, the text of a notification of Nestor's, not a turn
        kept silent on. What a turn looks things up with, so that a follow-up keeps its subject."""
        await self._load()
        current = self._open.get(address)
        if current is None or current.id != conversation:
            return []
        return [text for turn, text in current.opened.items() if turn != besides][-limit:]

    async def reactions(self, address: Address, *, besides: str | None = None) -> list[Reaction]:
        """What people reacted with in the session since its latest turn but `besides` (the one being answered) was
        opened, as they stand (`standing`), with the words of the message when it is among the session's latest."""
        events = await self.journal.history(
            UserTurn, NotificationTurn, AssistantTurn, MessageReacted,
            session=address.session, newest_first=True, limit=REACTIONS_LOOKBACK,
        )  # fmt: skip
        said = {e.id: (e.text, isinstance(e, AssistantTurn)) for e in events if isinstance(e, UserTurn | AssistantTurn)}
        since: list[MessageReacted] = []
        for event in events:
            if isinstance(event, UserTurn | NotificationTurn) and event.exchange.turn_id != besides:
                break
            if isinstance(event, MessageReacted) and event.person is not None:
                since.append(event)
        return [
            Reaction(e.person, e.emoji, *said.get(e.message, (None, False)))
            for e in standing(reversed(since))
            if e.person is not None and e.emoji is not None
        ]

    async def ongoing(self, *, besides: Address, limit: int = ELSEWHERE) -> list[Ongoing]:
        """The conversations still open in the other sessions, the most recent first, at most `limit`: what Nestor is
        doing elsewhere. Open: its last turn is more recent than the silence that ends a conversation there, through
        the medium people last spoke in it (written when only Nestor did). Those over are forgotten."""
        await self._load()
        now = self._clock()
        self._forget_over(now)
        still = []
        for address, open_ in self._open.items():
            medium = open_.medium or Medium.WRITTEN
            if address != besides and self._open_at(address, medium, open_.last, now):
                still.append(Ongoing(address, medium, tuple(open_.people), open_.last))
        return sorted(still, key=lambda o: o.last, reverse=True)[:limit]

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
        current = self._open.get(address)
        if current is not None and current.id == exchange.conversation_id:
            current.last = self._clock()

    def wrote(self, event: Event) -> None:
        """A turn wrote `event`: its conversation went on now, if it is still the session's (only `turn` opens one: a
        late answer of an earlier turn never brings its conversation back)."""
        if isinstance(event, AnswerCut):
            self._cut(event)
            return
        if (
            not isinstance(event, UserTurn | NotificationTurn | AssistantTurn | AnswerWithheld)
            or event.exchange is None
        ):
            return
        current = self._open.get(event.address)
        if current is not None and current.id == event.exchange.conversation_id:
            self._take(event, self._clock())

    def over_after_s(self, address: Address) -> float:
        """The silence after which a conversation at this address is over whatever comes next: the longest
        its mediums allow (a spoken question may still get a typed follow-up)."""
        return max(self._ends_after_s(address, medium) for medium in Medium)

    async def current(self, address: Address, medium: Medium) -> str | None:
        """The session's open conversation for a turn through `medium`, without starting one; `None`
        when it has none."""
        await self._load()
        current = self._live(address, medium, self._clock())
        return current.id if current else None

    async def language(
        self, address: Address, medium: Medium, *, said: tuple[str, Locale | None] | None = None
    ) -> Locale:
        """The language of the session's open conversation for a turn through `medium`: the household's, until a
        person speaks another of its languages there for a whole turn (`SWITCH_WORDS` words or more). A few words
        heard as another language, or one the household does not speak, change nothing; what is typed neither (the
        model follows the text). `said`: the words of a turn not written yet and the language they were heard in,
        counted as if written."""
        text, heard = said or ("", None)
        if heard is not None and self._switches(text, heard):
            return heard
        await self._load()
        current = self._live(address, medium, self._clock())
        return current.language if current is not None and current.language else self._languages[0]

    def _live(self, address: Address, medium: Medium, now: datetime) -> _Open | None:
        current = self._open.get(address)
        return current if current is not None and self._open_at(address, medium, current.last, now) else None

    def _open_at(self, address: Address, medium: Medium, last: datetime, now: datetime) -> bool:
        """Whether a conversation whose last turn was at `last` is still open `now`, for a turn through `medium`."""
        return now - last <= timedelta(seconds=self._ends_after_s(address, medium))

    def _forget_over(self, now: datetime) -> None:
        """Forget the conversations no turn may follow up any more, whatever its medium."""
        for address in [a for a, o in self._open.items() if now - o.last > timedelta(seconds=self.over_after_s(a))]:
            del self._open[address]

    async def _load(self) -> None:
        """Rebuild each session's latest conversation from the journal, once: only the turns no silence could have
        ended yet (`LONGEST_SILENCE_S`), when its last turn was, who spoke or was told in it and how."""
        if self._loaded:
            return
        async with self._loading:
            if self._loaded:
                return
            now = self._clock()
            since = now - timedelta(seconds=LONGEST_SILENCE_S)
            for event in await self.journal.history(
                UserTurn, NotificationTurn, AssistantTurn, AnswerWithheld, AnswerCut, since=since
            ):
                if isinstance(event, AnswerCut):
                    self._cut(event)
                else:
                    self._take(event, event.at)
            self._forget_over(now)
            self._loaded = True

    def _take(self, event: UserTurn | NotificationTurn | AssistantTurn | AnswerWithheld, at: datetime) -> None:
        """The conversation of `event` went on `at`: the session's latest one from now on; who spoke or was told in
        it, what opened its latest turns, and how people speak there. A turn kept silent on opened nothing."""
        if event.exchange is None:  # an answer outside any turn
            return
        current = self._open.get(event.address)
        if isinstance(event, AnswerWithheld):
            if current is not None and current.id == event.exchange.conversation_id:
                current.opened.pop(event.exchange.turn_id, None)
            return
        if current is None or current.id != event.exchange.conversation_id:
            current = self._open[event.address] = _Open(event.exchange.conversation_id, at)
        current.last = at
        if isinstance(event, UserTurn | NotificationTurn):
            current.people[event.person] = None
            _opening(current.opened, event.exchange.turn_id, event.text)
        if isinstance(event, UserTurn):
            current.medium = event.medium
            if self._switches(event.text, event.language):
                current.language = event.language
        if isinstance(event, AssistantTurn):
            current.answered = (event.id, event.text)

    def _cut(self, cut: AnswerCut) -> None:
        """Only `cut.heard` reached the people of the conversation whose last answer it cuts, if it still is."""
        for current in self._open.values():
            if current.answered and current.answered[0] == cut.answer:
                current.answered = (cut.answer, cut.heard)

    def _switches(self, text: str, language: Locale | None) -> bool:
        """Whether a turn saying `text`, heard in `language`, changes the language its conversation is spoken in: a
        whole turn its transcription heard in one of the household's languages (what is typed says none)."""
        return language in self._languages and len(text.split()) >= SWITCH_WORDS


def standing(reactions: Iterable[MessageReacted]) -> list[MessageReacted]:
    """The reactions that stand among `reactions` (oldest first): the latest of each one's to each message, in the
    order they were given, those taken away left out."""
    latest: dict[tuple[PersonId | None, str], MessageReacted] = {}
    for reaction in reactions:
        key = (reaction.person, reaction.message)
        latest.pop(key, None)  # a new one comes after the others
        latest[key] = reaction
    return [reaction for reaction in latest.values() if reaction.emoji is not None]


def _opening(opened: dict[str, str], turn: str, text: str) -> None:
    """`text` opened `turn`, after what it said in it already (words said in two goes): the latest of `opened`, which
    keeps `OPENINGS`."""
    if not text.strip():
        return
    opened[turn] = " ".join(part for part in (opened.pop(turn, ""), text.strip()) if part)
    for oldest in list(opened)[:-OPENINGS]:
        del opened[oldest]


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
