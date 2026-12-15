"""A person's thread with Nestor, read from the journal: what they wrote on the web and what Nestor answered there,
with the tools it called on the way; what Nestor brought them there by itself; and what it brought them by itself on
another channel they read (their `reach`), marked with that channel: it rang there, and is only shown here.

Read backwards by pages, a turn never split between two; how far it was read is the account's `ReadMarks`."""

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from nestor.admin.api.v1.chat.schemas import (
    ChatFileOut,
    ChatMessageOut,
    ChatRole,
    ChatToolOut,
    MentionOut,
    SentOnOut,
    ToolState,
)
from nestor.admin.presentation import Phrasebook, subject
from nestor.core import Event, PersonId, SessionId
from nestor.core.i18n import Message
from nestor.modules.channels import Address, AttachmentKind
from nestor.modules.cognition.tools import ToolCalled, ToolCompleted, ToolDeferred, ToolReturned
from nestor.modules.conversation import AnswerAttached, AnswerFailed, AssistantTurn, NotificationTurn, UserTurn
from nestor.modules.household import Person, Reach
from nestor.modules.journal import Entry, EventLog, LogQuery

OPENINGS = frozenset({UserTurn.event_type, NotificationTurn.event_type})  # what opens a turn
TYPES = OPENINGS | {
    e.event_type
    for e in (AssistantTurn, AnswerAttached, AnswerFailed, ToolCalled, ToolCompleted, ToolDeferred, ToolReturned)
}
PAGE_SCAN = 2_000  # entries read at most for one page, when the other channels hold most of what is read
UNREAD_LIMIT = 100  # unread messages are counted up to it


@dataclass(frozen=True, slots=True)
class Thread:
    """`address`: the thread on the web; `elsewhere`: the sessions of the other places `person` reads Nestor in
    writing."""

    address: Address
    person: PersonId
    elsewhere: frozenset[SessionId]

    @classmethod
    def of(cls, address: Address, person: Person, reach: Reach) -> "Thread":
        return cls(address, person.id, frozenset(a.session for a in reach.addresses(person) if a != address))

    @property
    def sessions(self) -> list[SessionId]:
        """Every session it shows, its own first."""
        return [self.address.session, *sorted(self.elsewhere)]

    async def page(self, log: EventLog, *, before: int | None, limit: int) -> tuple[list[Entry], int | None]:
        """About `limit` of its entries before position `before`, oldest first, starting with a turn's opening; and the
        cursor of the page before, `None` at the thread's start. A turn longer than `PAGE_SCAN` entries is cut."""
        sessions = frozenset(self.sessions)
        read: list[Entry] = []  # oldest first
        while True:
            batch = await log.read(
                LogQuery(
                    types=TYPES,
                    sessions=sessions,
                    before=read[0].position if read else before,
                    newest_first=True,
                    limit=limit,
                )
            )
            read = batch[::-1] + read
            if len(batch) < limit:
                return self._shown(read), None
            shown = self._shown(read)
            positions = [e.position for e in shown]
            # the latest opening with at least `limit` shown from it: the turn it opens stays whole on this page
            for start in (i for i in range(len(read) - 1, -1, -1) if read[i].type in OPENINGS):
                if len(shown) - bisect_left(positions, read[start].position) >= limit:
                    return self._shown(read[start:]), read[start].position
            if len(read) >= PAGE_SCAN:
                return shown, read[0].position

    async def unread(self, log: EventLog, seen: int) -> int:
        """Nestor's messages on the web after position `seen`, up to `UNREAD_LIMIT`. What it wrote elsewhere rang
        there: it is not unread here."""
        query = LogQuery(
            types=frozenset({AssistantTurn.event_type}), session=self.address.session, after=seen, limit=UNREAD_LIMIT
        )
        return len(await log.read(query))

    def _shown(self, entries: Sequence[Entry]) -> list[Entry]:
        """What the thread shows of `entries`: all of the web's; of the other places, only what Nestor brought this
        person by itself and wrote of it."""
        kept: list[Entry] = []
        brought: set[str] = set()  # the turns Nestor opened for them elsewhere
        for entry in entries:
            if entry.record["session"] == self.address.session:
                kept.append(entry)
                continue
            event = entry.event()
            if isinstance(event, NotificationTurn) and event.person == self.person:
                brought.add(event.exchange.turn_id)
                kept.append(entry)
            elif (
                isinstance(event, AssistantTurn | AnswerAttached)
                and event.exchange
                and event.exchange.turn_id in brought
            ):
                kept.append(entry)
        return kept

    def messages(
        self, entries: Sequence[Entry], words: Phrasebook, assistant: str, kinds: Mapping[str, str]
    ) -> list[ChatMessageOut]:
        """Its messages in the order they were written, each tool call where it was made; `assistant` is its name,
        `kinds` the adapter of each channel by its name."""
        messages: list[ChatMessageOut] = []
        answers: dict[str, ChatMessageOut] = {}
        calls: dict[str, ChatToolOut] = {}

        def add(message: ChatMessageOut) -> ChatMessageOut:
            messages.append(message)
            return message

        for entry in entries:
            event = entry.event()
            match event:
                case UserTurn():
                    said = [a.transcript for a in event.attachments if a.kind is AttachmentKind.VOICE and a.transcript]
                    text = event.text.removesuffix("\n".join(said)).strip() if said else event.text
                    files = [ChatFileOut.at(entry.position, i, a) for i, a in enumerate(event.attachments)]
                    mentions = [MentionOut.of(m) for m in event.mentions]
                    add(self._message(entry, event, kinds, ChatRole.PERSON, text, files=files, mentions=mentions))
                case NotificationTurn():
                    note = words.text(Message("journal-subject", subject(event.about)))
                    add(self._message(entry, event, kinds, ChatRole.NOTE, note))
                case AssistantTurn():
                    answer = self._message(
                        entry, event, kinds, ChatRole.ASSISTANT, event.text, interrupted=event.interrupted
                    )
                    answers[event.id] = add(answer)
                case AnswerAttached():
                    if (answer := answers.get(event.answer)) is not None:
                        answer.files += [ChatFileOut.at(entry.position, i, a) for i, a in enumerate(event.files)]
                case AnswerFailed():
                    said = words.text(Message.of("journal-answer-failed", assistant=assistant))
                    add(self._message(entry, event, kinds, ChatRole.FAILED, said))
                case ToolCalled() | ToolDeferred():
                    call = calls.get(event.call_id)
                    if call is None:
                        call = calls[event.call_id] = ChatToolOut(
                            call=event.call_id,
                            name=event.name,
                            state=ToolState.RUNNING,
                            arguments=dict(event.arguments),
                            output=None,
                            duration_s=None,
                        )
                        add(self._message(entry, event, kinds, ChatRole.TOOL, "", tool=call))
                    if isinstance(event, ToolDeferred):
                        call.state = ToolState.BACKGROUND
                case ToolCompleted() | ToolReturned():
                    if (call := calls.get(event.call_id)) is not None:
                        call.state = ToolState.DONE if event.ok else ToolState.FAILED
                        call.output, call.duration_s = event.output, event.duration_s
        return messages

    def _message(
        self,
        entry: Entry,
        event: Event,
        kinds: Mapping[str, str],
        role: ChatRole,
        text: str,
        *,
        files: list[ChatFileOut] | None = None,
        mentions: list[MentionOut] | None = None,
        interrupted: bool = False,
        tool: ChatToolOut | None = None,
    ) -> ChatMessageOut:
        exchange = getattr(event, "exchange", None)
        address = getattr(event, "address", None)
        elsewhere = address.channel if isinstance(address, Address) and address != self.address else None
        return ChatMessageOut(
            position=entry.position,
            id=event.id,
            at=event.at,
            role=role,
            turn=exchange.turn_id if exchange else None,
            text=text,
            files=files or [],
            mentions=mentions or [],
            interrupted=interrupted,
            tool=tool,
            sent_on=SentOnOut(name=elsewhere, kind=kinds.get(elsewhere)) if elsewhere else None,
        )
