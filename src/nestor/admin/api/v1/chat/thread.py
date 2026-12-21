"""A person's thread with Nestor, read from the journal: what they wrote on the web and what Nestor answered there,
and what Nestor brought them there by itself. What it brought them on another channel rang there, and stays there.

Read backwards by pages, a turn never split between two, each message with the reactions it has now; what is logged
in it as it is (`news`, for the live stream); how far it was read is the account's `ReadMarks`."""

from collections.abc import Sequence
from dataclasses import dataclass

from nestor.admin.api.v1.chat.schemas import (
    ChatFileOut,
    ChatMessageOut,
    ChatQuoteOut,
    ChatReactionOut,
    ChatRole,
    MentionOut,
)
from nestor.admin.presentation import Phrasebook
from nestor.core import Event, PersonId
from nestor.core.i18n import Message
from nestor.modules.channels import Address, AttachmentKind, Quoted
from nestor.modules.conversation import (
    AnswerFailed,
    AssistantTurn,
    MessageReacted,
    NotificationTurn,
    UserTurn,
    standing,
)
from nestor.modules.journal import Entry, EventLog, LogQuery

OPENINGS = frozenset({UserTurn.event_type, NotificationTurn.event_type})  # what opens a turn
SAID = frozenset({AssistantTurn.event_type, AnswerFailed.event_type})  # what Nestor says in it: what is unread
TYPES = OPENINGS | SAID
PAGE_MARGIN = 20  # entries read beyond a page's size, where the opening of its first turn usually is
PAGE_SCAN = 2_000  # entries read at most for one page
UNREAD_LIMIT = 100  # unread messages are counted up to it
MESSAGES = frozenset({UserTurn.event_type, AssistantTurn.event_type})  # what one reacts to, or answers
REACTIONS = frozenset({MessageReacted.event_type})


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

    async def unread(self, log: EventLog, seen: int) -> int:
        """Nestor's messages in it after position `seen` (an answer that failed included), up to `UNREAD_LIMIT`."""
        return await log.count(LogQuery(types=SAID, session=self.address.session, after=seen, limit=UNREAD_LIMIT))

    async def message(self, log: EventLog, position: int) -> UserTurn | AssistantTurn | None:
        """Its message logged at `position`: one a person wrote or Nestor answered; `None` when there is none."""
        query = LogQuery(types=MESSAGES, session=self.address.session, after=position - 1, limit=1)
        found = next((e.event() for e in await log.read(query) if e.position == position), None)
        return found if isinstance(found, UserTurn | AssistantTurn) else None

    async def reactions(self, log: EventLog, messages: Sequence[ChatMessageOut]) -> None:
        """Set the reactions `messages` (a page, oldest first) have now: those given since the first of them."""
        if not messages:
            return
        ids = {message.id for message in messages}
        query = LogQuery(types=REACTIONS, session=self.address.session, after=messages[0].position)
        given = [e for entry in await log.read(query) if isinstance(e := entry.event(), MessageReacted)]
        by_message: dict[str, list[ChatReactionOut]] = {}
        for reaction in standing(r for r in given if r.message in ids):
            assert reaction.emoji is not None  # those that stand
            by_message.setdefault(reaction.message, []).append(
                ChatReactionOut(by=role_of(reaction.person), emoji=reaction.emoji)
            )
        for message in messages:
            message.reactions = by_message.get(message.id, [])

    def news(
        self, entries: Sequence[Entry], words: Phrasebook, assistant: str
    ) -> list[tuple[int, ChatMessageOut | MessageReacted]]:
        """What `entries` (just logged, in order) bring to it, each with its position: a message, or a reaction given
        or taken away."""
        news: list[tuple[int, ChatMessageOut | MessageReacted]] = []
        for entry in entries:
            if entry.record.get("session") != self.address.session:
                continue
            if entry.type in TYPES:
                news += [(entry.position, message) for message in self.messages([entry], words, assistant)]
            elif entry.type == MessageReacted.event_type and isinstance(event := entry.event(), MessageReacted):
                news.append((entry.position, event))
        return news

    def messages(self, entries: Sequence[Entry], words: Phrasebook, assistant: str) -> list[ChatMessageOut]:
        """Its messages in the order they were written; `assistant` is its name. What Nestor brought by itself reads
        as any of its messages, and the tools it used on the way are not shown."""
        messages: list[ChatMessageOut] = []
        for entry in entries:
            event = entry.event()
            match event:
                case UserTurn():
                    files = [ChatFileOut.at(entry.position, i, a) for i, a in enumerate(event.attachments)]
                    mentions = [MentionOut.of(m) for m in event.mentions]
                    quote = _quote(event.replies_to) if event.replies_to else None
                    messages.append(
                        _message(entry, event, ChatRole.PERSON, _typed(event), files, mentions=mentions, quote=quote)
                    )
                case AssistantTurn():
                    files = [ChatFileOut.at(entry.position, i, a) for i, a in enumerate(event.attachments)]
                    messages.append(_message(entry, event, ChatRole.ASSISTANT, event.text, files))
                case AnswerFailed():
                    said = words.text(Message.of("journal-answer-failed", assistant=assistant))
                    messages.append(_message(entry, event, ChatRole.FAILED, said, []))
        return messages


def role_of(person: PersonId | None) -> ChatRole:
    """Whose a message or a reaction is in a person's thread: theirs, or Nestor's (`None`)."""
    return ChatRole.ASSISTANT if person is None else ChatRole.PERSON


def _quote(quoted: Quoted) -> ChatQuoteOut:
    return ChatQuoteOut(id=quoted.id, role=role_of(quoted.person), text=quoted.text)


def quoted(message: UserTurn | AssistantTurn) -> Quoted:
    """A message of the thread as one that answers it quotes it: what the page showed of it."""
    if isinstance(message, AssistantTurn):
        return Quoted(message.id, message.text)
    return Quoted(message.id, _typed(message) or message.text, message.person)


def _typed(message: UserTurn) -> str:
    """What the person typed: their message's text without what their voice messages said, which the page plays."""
    said = [a.transcript for a in message.attachments if a.kind is AttachmentKind.VOICE and a.transcript]
    return message.text.removesuffix("\n".join(said)).strip() if said else message.text


def _message(
    entry: Entry,
    event: Event,
    role: ChatRole,
    text: str,
    files: list[ChatFileOut],
    *,
    mentions: list[MentionOut] | None = None,
    quote: ChatQuoteOut | None = None,
) -> ChatMessageOut:
    return ChatMessageOut(
        position=entry.position,
        id=event.id,
        at=event.at,
        role=role,
        text=text,
        files=files,
        mentions=mentions or [],
        reply_to=quote,
        reactions=[],
    )
