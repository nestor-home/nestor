"""Events of the dialogue, whatever the channel (voice, messaging, web), each with the conversation
and the turn it belongs to (`exchange`)."""

from nestor.core import Event, PersonId
from nestor.core.i18n import Locale
from nestor.modules.channels import Address, Exchange, Medium, Quoted
from nestor.modules.conversation.types import About, Attached, Handled, Mentioned, Passed
from nestor.modules.identity import Speaker
from nestor.modules.journal import FileRef


class UserTurn(Event, event_type="conversation.turn.user"):
    """A message to the assistant, said or typed (`medium`), and who said it as far as anyone knows (`speaker`). Its
    `exchange.turn_id` is the turn it opens.

    `text` is the person's words: what they typed, then what their voice messages said. `attachments` are the files
    that came with it, voice messages included; `mentions` what the words name with `@`. `language`: of the household's,
    the one its transcription heard it said in, when it says one. `replies_to`: the message it answers, as it was,
    when the person chose one."""

    address: Address
    text: str
    exchange: Exchange
    medium: Medium
    speaker: Speaker
    attachments: tuple[Attached, ...] = ()
    mentions: tuple[Mentioned, ...] = ()
    language: Locale | None = None
    replies_to: Quoted | None = None

    @property
    def person(self) -> PersonId | None:
        return self.speaker.person


class SpeakerDeclared(Event, event_type="speaker.declared"):
    """Someone on a shared device said who they are: it holds for the turns of the conversation in the voice that
    said it, and for those that give no voice (all of them without a voice model). It personalises; it never
    authorises."""

    address: Address
    person: PersonId
    exchange: Exchange | None = None


class NotificationTurn(Event, event_type="conversation.turn.notification"):
    """A notification Nestor brought into the conversation (a task's result, an alert, a message to pass on): it opens
    the turn its answer belongs to. Said by nobody in the conversation; `person` is whom it is for."""

    address: Address
    text: str
    about: About
    exchange: Exchange
    person: PersonId | None = None
    thread: str | None = None  # what it continues (`Notification.thread`)
    seen: tuple[FileRef, ...] = ()  # pictures a tool took, for the model to look at (`Notification.seen`)
    private: str | None = None  # all that may show of it where others may see (`Notification.private`)


class AssistantTurn(Event, event_type="conversation.turn.assistant"):
    """What the user actually received: on voice, only the part played before an interruption. In the turn it
    answers: a person's message, or a notification of Nestor's (an unprompted message), whose `private` it carries:
    all that may show of it where others may see (a notification on a locked phone). `attachments`: the files that
    went with it, kept like the files people send: its recording when it went as a voice message, what tools made
    for it (a picture)."""

    address: Address
    text: str
    interrupted: bool = False
    attachments: tuple[Attached, ...] = ()
    exchange: Exchange | None = None  # None outside a turn: composed, or cut before its turn began
    private: str | None = None


class AnswerWithheld(Event, event_type="conversation.turn.withheld"):
    """The assistant kept silent: what it heard in the room was not said to it (people talking to each other).
    `reason` says why, in its words; `checked`: the addressed check (`agent.addressed`) decided, before the assistant
    said anything."""

    address: Address
    reason: str = ""
    checked: bool = False
    exchange: Exchange


class HandledAtHome(Event, event_type="conversation.turn.home"):
    """The home system's own assistant did the action the turn's words ask (`LocalCommands`), as Nestor's own: what
    came of it, what it wrote of it (`speech`, never said) and what it acted on (`done`). Done, nothing was said and
    the surface showed it; failed, the model answered, knowing."""

    address: Address
    outcome: Handled
    speech: str = ""
    done: str = ""
    exchange: Exchange


class PassedByHome(Event, event_type="conversation.turn.home.passed"):
    """The home system's own assistant was asked first and left the turn's words to the model, having done nothing."""

    address: Address
    reason: Passed
    exchange: Exchange


class AnswerFailed(Event, event_type="conversation.turn.failed"):
    """No model could answer the turn, nor any of its fallbacks: the surface showed it failed (`Signal.FAILED`), and
    nothing was said in Nestor's name. `reason` is what the last model said of it."""

    address: Address
    reason: str
    exchange: Exchange


class AnswerAbandoned(Event, event_type="conversation.turn.abandoned"):
    """An answer stopped before it was over: the person wrote again (the next turn answers it all: steering), said more
    aloud once it had acted (answered after it), or stopped it. What was still being written was dropped, never sent;
    the answer's messages sent before stand, and so does what its tools did. The model reads it in the conversation,
    where it happened."""

    address: Address
    exchange: Exchange


class MessageReacted(Event, event_type="conversation.reaction"):
    """Someone reacted to a message of the session with an emoji, as on a messaging app: `person`, or the assistant
    (`None`). One reaction each per message: a new one takes the place of theirs, and `emoji` `None` takes it away. A
    reaction opens no turn and asks for no answer: the model is told a person's in its next turn."""

    address: Address
    message: str  # the id of the message: a `UserTurn`'s or an `AssistantTurn`'s
    emoji: str | None
    person: PersonId | None = None


class ConversationCompacted(Event, event_type="conversation.compacted"):
    """The start of a long conversation, summed up for the model in place of its turns (`Compaction`): `summary`
    covers every turn up to `through` (a turn id) and the earlier summary of it, if any. Only that conversation's
    history reads it."""

    address: Address
    conversation_id: str
    through: str
    summary: str


class AnswerCut(Event, event_type="conversation.turn.cut"):
    """The user cut in while a fully written answer was still being spoken: only `heard` reached them."""

    answer: str  # id of the AssistantTurn
    heard: str
    exchange: Exchange | None = None  # the turn of the answer it cuts
