"""A person's thread with Nestor, read from the journal: what they wrote on the web and what Nestor answered there,
and what Nestor brought them there by itself. What it brought them on another channel rang there, and stays there.

Read backwards by pages, a turn never split between two, each message with the reactions it has now; what changes in
it, as it is logged (`changes` and `reacted`, for the live stream); how far it was read is the account's
`ReadMarks`."""

from collections.abc import Sequence
from dataclasses import dataclass

from nestor.admin.api.v1.chat.schemas import (
    ChatFileOut,
    ChatMessageOut,
    ChatQuoteOut,
    ChatReactionOut,
    ChatRole,
    ChatUnreadOut,
    MentionOut,
)
from nestor.admin.presentation import Phrasebook
from nestor.core import Event
from nestor.core.i18n import Message
from nestor.modules.channels import Address, AttachmentKind, Quoted
from nestor.modules.conversation import (
    AnswerAttached,
    AnswerFailed,
    AssistantTurn,
    MessageReacted,
    NotificationTurn,
    UserTurn,
)
from nestor.modules.journal import Entry, EventLog, LogQuery

OPENINGS = frozenset({UserTurn.event_type, NotificationTurn.event_type})  # what opens a turn
TYPES = OPENINGS | {e.event_type for e in (AssistantTurn, AnswerAttached, AnswerFailed)}
PAGE_MARGIN = 20  # entries read beyond a page's size, where the opening of its first turn usually is
PAGE_SCAN = 2_000  # entries read at most for one page
UNREAD_LIMIT = 100  # unread messages are counted up to it
SAID = frozenset({AssistantTurn.event_type, AnswerFailed.event_type})  # what Nestor says in it: what is unread
TAKEN_SCAN = 200  # the person's last messages, where one sent again is looked for
ANSWER_SCAN = 200  # how far back the answer a file was attached to is looked for
MESSAGES = frozenset({UserTurn.event_type, AssistantTurn.event_type})  # what one reacts to, or answers
REACTIONS = frozenset({MessageReacted.event_type})
REACTION_SCAN = 5_000  # the reactions read at most for one page: those to its messages, given since


@dataclass(frozen=True, slots=True)
class Thread:
    """`address`: the person's thread on the web."""

    address: Address

    async def page(self, log: EventLog, *, before: int | None, limit: int) -> tuple[list[Entry], int | None]:
        """About `limit` of its entries before position `before`, oldest first, starting with a turn's opening; and the
        cursor of the page before, `None` at the thread's start. A turn longer than `PAGE_SCAN` entries is cut."""
        read: list[Entry] = []  # newest first
        size = limit + PAGE_MARGIN
        while True:
            batch = await log.read(
                LogQuery(
                    types=TYPES,
                    session=self.address.session,
                    before=read[-1].position if read else before,
                    newest_first=True,
                    limit=size,
                )
            )
            scanned = max(len(read), limit - 1)  # what was looked through already, and what is too new to open it
            read += batch
            # the latest opening with at least `limit` from it: the turn it opens stays whole on this page
            start = next((i for i in range(scanned, len(read)) if read[i].type in OPENINGS), None)
            # the thread's very first entry opens no page before it
            if start is not None and (start < len(read) - 1 or len(batch) == size):
                return read[start::-1], read[start].position
            if len(batch) < size:
                return read[::-1], None
            if len(read) >= PAGE_SCAN:
                return read[::-1], read[-1].position
            size *= 2

    async def unread(self, log: EventLog, seen: int) -> ChatUnreadOut:
        """How far it was read (`seen`), and Nestor's messages in it since (an answer that failed included), up to
        `UNREAD_LIMIT`."""
        query = LogQuery(types=SAID, session=self.address.session, after=seen, limit=UNREAD_LIMIT)
        return ChatUnreadOut(session=self.address.session, seen=seen, unread=await log.count(query))

    async def holds(self, log: EventLog, message_id: str) -> bool:
        """Whether one of the person's last messages in it is logged under `message_id`."""
        query = LogQuery(
            types=frozenset({UserTurn.event_type}), session=self.address.session, newest_first=True, limit=TAKEN_SCAN
        )
        return any(entry.record.get("id") == message_id for entry in await log.read(query))

    async def message(self, log: EventLog, position: int) -> UserTurn | AssistantTurn | None:
        """Its message logged at `position`: one a person wrote or Nestor answered; `None` when there is none."""
        query = LogQuery(types=MESSAGES, session=self.address.session, after=position - 1, limit=1)
        found = next((e.event() for e in await log.read(query) if e.position == position), None)
        return found if isinstance(found, UserTurn | AssistantTurn) else None

    async def reactions(self, log: EventLog, entries: Sequence[Entry]) -> dict[str, list[ChatReactionOut]]:
        """The reactions the messages of `entries` (a page, oldest first) have now, by message id: given after the
        page's first entry, up to `REACTION_SCAN`."""
        if not entries:
            return {}
        query = LogQuery(types=REACTIONS, session=self.address.session, after=entries[0].position, limit=REACTION_SCAN)
        current: dict[str, dict[ChatRole, str | None]] = {}
        for entry in await log.read(query):
            event = entry.event()
            if isinstance(event, MessageReacted):
                by = current.setdefault(event.message, {})
                by.pop(reactor(event), None)  # a new one comes after the others
                by[reactor(event)] = event.emoji
        return {
            message: [ChatReactionOut(by=by, emoji=emoji) for by, emoji in given.items() if emoji is not None]
            for message, given in current.items()
        }

    def reacted(self, entries: Sequence[Entry]) -> list[tuple[int, MessageReacted]]:
        """The reactions given in it among `entries` (just logged, in order), with their positions."""
        return [
            (entry.position, event)
            for entry in entries
            if entry.record.get("session") == self.address.session
            and entry.type == MessageReacted.event_type
            and isinstance(event := entry.event(), MessageReacted)
        ]

    def holding(self, entry: Entry) -> bool:
        """Whether `entry` is one of its own: what makes or changes one of its messages."""
        return entry.record.get("session") == self.address.session and entry.type in TYPES

    async def changes(
        self, log: EventLog, entries: Sequence[Entry], words: Phrasebook, assistant: str
    ) -> list[tuple[int, ChatMessageOut]]:
        """What `entries` (just logged, in order) make or change of its messages, each with the position of the entry
        that did: a message written, or an answer the files made for it were attached to, whole."""
        changes: list[tuple[int, ChatMessageOut]] = []
        answers: dict[str, ChatMessageOut] = {}
        for entry in entries:
            if not self.holding(entry):
                continue
            event = entry.event()
            if isinstance(event, AnswerAttached) and event.answer not in answers:
                earlier = await log.read(
                    LogQuery(
                        types=frozenset({AssistantTurn.event_type, AnswerAttached.event_type}),
                        session=self.address.session,
                        before=entry.position,
                        newest_first=True,
                        limit=ANSWER_SCAN,
                    )
                )
                self.messages([e for e in reversed(earlier) if _answers(e, event.answer)], words, assistant, answers)
            changed = self.messages([entry], words, assistant, answers)
            if isinstance(event, AnswerAttached):
                changed = [answers[event.answer]] if event.answer in answers else []
            changes += [(entry.position, message.model_copy(deep=True)) for message in changed]
        return changes

    def messages(
        self,
        entries: Sequence[Entry],
        words: Phrasebook,
        assistant: str,
        answers: dict[str, ChatMessageOut] | None = None,
        reactions: dict[str, list[ChatReactionOut]] | None = None,
    ) -> list[ChatMessageOut]:
        """Its messages in the order they were written; `assistant` is its name. What Nestor brought by itself reads
        as any of its messages, and the tools it used on the way are not shown. `answers`: Nestor's messages known so
        far, by id, which the files attached to them join; `reactions`: what each message has now, by id."""
        messages: list[ChatMessageOut] = []
        answers = {} if answers is None else answers
        reactions = reactions or {}
        for entry in entries:
            event = entry.event()
            match event:
                case UserTurn():
                    text = _typed(event)
                    files = [ChatFileOut.at(entry.position, i, a) for i, a in enumerate(event.attachments)]
                    mentions = [MentionOut.of(m) for m in event.mentions]
                    quote = _quote(event.replies_to) if event.replies_to else None
                    messages.append(
                        _message(entry, event, ChatRole.PERSON, text, files=files, mentions=mentions, reply_to=quote)
                    )
                case AssistantTurn():
                    answer = _message(entry, event, ChatRole.ASSISTANT, event.text, interrupted=event.interrupted)
                    messages.append(answers.setdefault(event.id, answer))
                case AnswerAttached():
                    if (answer := answers.get(event.answer)) is not None:
                        answer.files += [ChatFileOut.at(entry.position, i, a) for i, a in enumerate(event.files)]
                case AnswerFailed():
                    said = words.text(Message.of("journal-answer-failed", assistant=assistant))
                    messages.append(_message(entry, event, ChatRole.FAILED, said))
        for message in messages:
            message.reactions = reactions.get(message.id, message.reactions)
        return messages


def reactor(event: MessageReacted) -> ChatRole:
    """Who gave a reaction in a person's thread: them, or Nestor."""
    return ChatRole.ASSISTANT if event.person is None else ChatRole.PERSON


def _quote(quoted: Quoted) -> ChatQuoteOut:
    role = ChatRole.ASSISTANT if quoted.person is None else ChatRole.PERSON
    return ChatQuoteOut(id=quoted.id, role=role, text=quoted.text)


def quoted(message: UserTurn | AssistantTurn) -> Quoted:
    """A message of the thread as one that answers it quotes it: what the page showed of it."""
    if isinstance(message, AssistantTurn):
        return Quoted(message.id, message.text)
    return Quoted(message.id, _typed(message) or message.text, message.person)


def _typed(message: UserTurn) -> str:
    """What the person typed: their message's text without what their voice messages said, which the page plays."""
    said = [a.transcript for a in message.attachments if a.kind is AttachmentKind.VOICE and a.transcript]
    return message.text.removesuffix("\n".join(said)).strip() if said else message.text


def _answers(entry: Entry, answer: str) -> bool:
    """Whether `entry` is Nestor's message `answer`, or files attached to it."""
    payload = entry.record.get("payload")
    return entry.record.get("id") == answer or (isinstance(payload, dict) and payload.get("answer") == answer)


def _message(
    entry: Entry,
    event: Event,
    role: ChatRole,
    text: str,
    *,
    files: list[ChatFileOut] | None = None,
    mentions: list[MentionOut] | None = None,
    interrupted: bool = False,
    reply_to: ChatQuoteOut | None = None,
) -> ChatMessageOut:
    return ChatMessageOut(
        position=entry.position,
        id=event.id,
        at=event.at,
        role=role,
        text=text,
        files=files or [],
        mentions=mentions or [],
        interrupted=interrupted,
        reply_to=reply_to,
        reactions=[],
    )
