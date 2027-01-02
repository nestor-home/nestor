"""How the journal's turns read as the model's messages: pure functions, used by `Conversations.history`."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Protocol, TypeGuard

from nestor.core import Event, byte_size, new_id, shorten
from nestor.modules.channels import AttachmentKind, Exchange, Quoted
from nestor.modules.cognition.model import Document, Image, Message, Role, ToolCall
from nestor.modules.cognition.tools import ToolCalled, ToolCompleted, ToolDeferred
from nestor.modules.conversation.events import (
    AnswerAbandoned,
    AnswerCut,
    AnswerWithheld,
    AssistantTurn,
    HandledAtHome,
    NotificationTurn,
    UserTurn,
)
from nestor.modules.conversation.types import Attached, Handled, Notification
from nestor.modules.identity import Identified, Speaker
from nestor.modules.journal import FileRef

ABANDONED = (
    "[Your answer stopped here, cut short by them: what you were still writing was never sent; what you sent before "
    "and what your tools did stand]"
)
STILL_RUNNING = (
    "Not over when its turn was cut: it goes to its end by itself. Do not wait for it, nor call it again for the same "
    "request."
)
HOME_ACTION = "home_action"  # what an action the home did at once for the assistant is called in its history
QUOTE_CHARS = 500  # of the message a message answers, as the model reads it
IMAGE_BYTES = 5_000_000  # the most providers take for one image (Anthropic): a larger one is only mentioned
HISTORY_EVENTS = (
    UserTurn,
    NotificationTurn,
    AssistantTurn,
    AnswerAbandoned,
    AnswerCut,
    AnswerWithheld,
    HandledAtHome,
    ToolCalled,
    ToolCompleted,
    ToolDeferred,
)
type HistoryEvent = (
    UserTurn
    | NotificationTurn
    | AssistantTurn
    | AnswerAbandoned
    | AnswerCut
    | AnswerWithheld
    | HandledAtHome
    | ToolCalled
    | ToolCompleted
    | ToolDeferred
)  # one of `HISTORY_EVENTS`


type Names = Callable[[Speaker], str | None]


class InExchange(Protocol):
    @property
    def exchange(self) -> Exchange | None: ...


def in_conversation[E: InExchange](events: Iterable[E], conversation: str) -> list[E]:
    """The events of one conversation, in the order given."""
    return [e for e in events if e.exchange is not None and e.exchange.conversation_id == conversation]


def addressed[E: InExchange](events: Iterable[E]) -> list[E]:
    """The events, without the turns the assistant kept silent on (`AnswerWithheld`): talk heard in the room that was
    not said to it leaves no trace as words said to it."""
    events = list(events)
    aside = {e.exchange for e in events if isinstance(e, AnswerWithheld)}
    return [e for e in events if e.exchange is None or e.exchange not in aside]


def opens(event: object) -> TypeGuard[UserTurn | NotificationTurn]:
    """Whether `event` opens a turn: a person's message, or a notification of Nestor's."""
    return isinstance(event, UserTurn | NotificationTurn)


def after[E: InExchange](events: Sequence[E], through: str | None) -> list[E]:
    """The events of one conversation, in order, without those of turn `through`, the last its summary covers, nor of
    the turns opened before it: a person's message is written as it comes, so a turn may open while the one before it
    goes on, and its events mix with that one's. All of them when nothing is summed up, but for that turn's."""
    opened = [e.exchange.turn_id for e in events if opens(e)]
    if through in opened:  # with those opened before it, and what is left of turns opened earlier than `events`
        later = set(opened) - set(opened[: opened.index(through) + 1])  # a turn may open twice (words in a second go)
        return [e for e in events if e.exchange is None or e.exchange.turn_id in later]
    return [e for e in events if e.exchange is None or e.exchange.turn_id != through]


def from_a_turn[E](events: Sequence[E]) -> list[E]:
    """The events from the first that opens a turn: a window of the journal never begins halfway through one (an
    answer without what it answers, a tool's result without its call)."""
    start = next((i for i, e in enumerate(events) if opens(e)), len(events))
    return list(events[start:])


def summary_message(summary: str) -> Message:
    """The summary of the start of a conversation (`ConversationCompacted`) as the model reads it, before the turns
    that follow it: a user-role message that says what it is, not said by anyone in the conversation."""
    return Message.user(f"[The start of this conversation, summed up, not said by anyone here]\n{summary}")


def _done_at_home(event: HandledAtHome) -> tuple[Message, Message]:
    """An action the home system's own assistant took for the turn, as the model reads it: a call of its own and its
    result, as for any action it did. Failed, part of it may be done."""
    call = ToolCall(event.id, HOME_ACTION, {"action": event.done})
    if event.outcome is Handled.FAILED:
        said = f" ({event.speech})" if event.speech else ""
        result = f"failed, part of it may be done{said}"
    else:
        result = "done"
    return (
        Message(role=Role.ASSISTANT, tool_calls=(call,)),
        Message(role=Role.TOOL, content=result, tool_call_id=call.id),
    )


def running_at_home(action: str) -> tuple[Message, Message]:
    """An action the home system's own assistant is still doing, for a turn that was cut, as the model reads it."""
    call = ToolCall(new_id(), HOME_ACTION, {"action": action})
    return (
        Message(role=Role.ASSISTANT, tool_calls=(call,)),
        Message(role=Role.TOOL, content=STILL_RUNNING, tool_call_id=call.id),
    )


def heard(events: Iterable[Event]) -> dict[str, str]:
    """What was heard of each answer cut short, by the answer's id: all that reached the person."""
    return {e.answer: e.heard for e in events if isinstance(e, AnswerCut)}


type Shown = Mapping[str, Image | Document]
"""The files the model looks at itself, by digest: pictures it sees, documents it reads whole."""


def notification_message(notification: Notification, shown: Shown, sees: bool, *, rules: str = "") -> Message:
    """A notification as the model reads it: a user-role message that says it is a notification, not said by anyone in
    the conversation (models take such messages for the person's otherwise), with the pictures a tool took for it
    (`seen`), and the `rules` to answer it by when it opens the turn."""
    said = f"[Notification, not said by anyone here: {notification.about}]\n{notification.text}"
    if rules:
        said += f"\n\n[{rules}]"
    content, images = _looked(said, notification.seen, shown, sees)
    return Message.user(content, images=images)


def tool_message(call_id: str, output: str, seen: Sequence[FileRef], shown: Shown, sees: bool) -> Message:
    """A call's result as the model reads it, with the pictures the tool gave it to look at."""
    content, images = _looked(output, seen, shown, sees)
    return Message(role=Role.TOOL, content=content, tool_call_id=call_id, images=images)


def seen_attached(seen: Sequence[FileRef]) -> list[Attached]:
    """The pictures a tool gave the model, as the files of a conversation it may look at."""
    return [Attached(kind=AttachmentKind.IMAGE, blob=f.blob, name=f.name) for f in seen]


def _looked(text: str, seen: Sequence[FileRef], shown: Shown, sees: bool) -> tuple[str, tuple[Image, ...]]:
    """`text` followed by a note for each picture of `seen`, and those the model looks at."""
    attached = seen_attached(seen)
    images = tuple(f for a in attached if isinstance(f := shown.get(a.blob.digest), Image))
    return "\n".join(p for p in (text, *(_note(a, shown, sees) for a in attached)) if p), images


def user_message(
    text: str,
    attachments: Sequence[Attached],
    speaker: Speaker,
    *,
    names: Names | None = None,
    shown: Shown | None = None,
    sees: bool = False,
    replies_to: Quoted | None = None,
) -> Message:
    """A person's message as the model reads it (a `UserTurn`, or one not written yet): what it answers when the
    person chose a message (`replies_to`), their words, labelled on a shared device with who said it when `names`
    knows, and a note for each file that came with it. `shown` are the files the model looks at itself, by digest;
    `sees` tells whether it sees images at all. What it cannot see or hear is said, so that it tells the person rather
    than ignore it."""
    shown = shown or {}
    name = names(speaker) if names and speaker.by is not Identified.ACCOUNT else None
    files = [shown[a.blob.digest] for a in attachments if a.blob.digest in shown]
    notes = [_note(a, shown, sees) for a in attachments]
    words = f"[{name}] {text}" if name and text else text
    quoted = _quoted(replies_to) if replies_to else None
    return Message.user(
        "\n".join(part for part in (quoted, *notes, words) if part),
        images=tuple(f for f in files if isinstance(f, Image)),
        documents=tuple(f for f in files if isinstance(f, Document)),
    )


def _quoted(quoted: Quoted) -> str:
    """The message a person's message answers, as the model reads it before their words."""
    whose = "your message" if quoted.person is None else "an earlier message of theirs"
    return f'[In reply to {whose}: "{shorten(quoted.text, QUOTE_CHARS)}"]'


def _note(attached: Attached, shown: Shown, sees: bool) -> str:
    named = f" ({attached.name})" if attached.name else ""
    if attached.blob.digest in shown and attached.kind is AttachmentKind.IMAGE:
        return f"[An image{named}, attached]"
    if attached.blob.digest in shown:  # its text still readable, by a model that ends up answering without the file
        ref = attached.read.ref if attached.read else None
        also = f"; its text also with read_result(ref={ref!r})" if ref else ""
        return f"[A document{named}, attached{also}]"
    if attached.kind is AttachmentKind.IMAGE:
        if not sees:
            return f"[An image{named} you cannot see: you do not see images]"
        if attached.blob.size > IMAGE_BYTES:
            return f"[An image{named} too large for you to see]"
        return f"[An image{named} sent earlier, no longer shown to you]"
    match attached.kind:
        case AttachmentKind.VOICE if attached.transcript:
            return "[Said in a voice message:]"
        case AttachmentKind.VOICE if attached.transcript == "":
            return "[A voice message in which nothing could be heard]"
        case AttachmentKind.VOICE:
            return "[A voice message you could not listen to: it could not be transcribed]"
        case AttachmentKind.AUDIO if attached.transcript:
            return f"[An audio file{named}, in which is said: {attached.transcript}]"
        case AttachmentKind.AUDIO:
            return f"[An audio file{named} you cannot listen to]"
        case AttachmentKind.FILE if attached.read and attached.read.ref:
            return (
                f"[A document{named}: read its text with read_result(ref={attached.read.ref!r}), "
                "or find a passage with search_result]"
            )
        case AttachmentKind.FILE if attached.read:
            return f"[A document{named} with no text to read, maybe a scan]"
        case _:
            return f"[A file{named}, {attached.blob.media_type}, {byte_size(attached.blob.size)}, that you cannot open]"


def to_messages(
    events: Sequence[Event], *, names: Names | None = None, shown: Shown | None = None, sees: bool = False
) -> tuple[Message, ...]:
    """Turn log events into model messages. A tool call without its result (its turn was cut
    while it ran) says so: what was asked is done once, not again. A message written just before a
    tool call goes back with it, as the model wrote them. An unprompted message comes after the notification that
    caused it, so an answer to it knows what it was about. A call that went on in the background keeps what the model
    received then; its result comes back later as a notification. On a shared device, where several people may
    speak in one conversation, `names` labels each message with who said it, when anyone knows. `shown` and `sees`
    say what the model looks at itself (`user_message`)."""
    shown = shown or {}
    results = {e.call_id: e for e in events if isinstance(e, ToolCompleted | ToolDeferred)}
    cut = heard(events)
    messages: list[Message] = []
    for event in events:
        if isinstance(event, UserTurn):
            said = user_message(
                event.text,
                event.attachments,
                event.speaker,
                names=names,
                shown=shown,
                sees=sees,
                replies_to=event.replies_to,
            )
            messages.append(said)
        elif isinstance(event, NotificationTurn):
            notification = Notification(event.text, event.about, seen=event.seen)
            messages.append(notification_message(notification, shown, sees))
        elif isinstance(event, AssistantTurn) and (text := cut.get(event.id, event.text)):
            messages.append(Message(role=Role.ASSISTANT, content=text))
        elif isinstance(event, HandledAtHome):
            messages += _done_at_home(event)
        elif isinstance(event, AnswerAbandoned):  # cut short by them: the model knows what they saw of it
            messages.append(Message.user(ABANDONED))
        elif isinstance(event, ToolCalled):
            result = results.get(event.call_id)
            call = ToolCall(event.call_id, event.name, event.arguments)
            before = messages[-1] if messages else None
            if before is not None and before.role is Role.ASSISTANT and not before.tool_calls:
                messages[-1] = Message(role=Role.ASSISTANT, content=before.content, tool_calls=(call,))
            else:
                messages.append(Message(role=Role.ASSISTANT, tool_calls=(call,)))
            seen = result.seen if isinstance(result, ToolCompleted) else ()
            output = result.output if result else STILL_RUNNING
            messages.append(tool_message(event.call_id, output, seen, shown, sees))
    return tuple(messages)
