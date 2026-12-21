"""Values of the dialogue, shared by every channel."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from nestor.core.i18n import Locale
from nestor.modules.channels import Attachment, AttachmentKind, Surface
from nestor.modules.household import Person
from nestor.modules.identity import Speaker
from nestor.modules.journal import BlobRef, FileRef

# of what a notification brings into a conversation: a task's long result keeps its beginning and end
NOTIFICATION_CHARS = 8000


class Handled(StrEnum):
    """What the home system's own assistant did with an action it took (`LocalCommands`)."""

    ACTED = "acted"  # it did what was asked: a light, a timer, a scene
    FAILED = "failed"  # it tried and may have done part of it, or nothing: what was done stands


class Passed(StrEnum):
    """Why the home system's own assistant left a request to the model, having done nothing."""

    NOT_UNDERSTOOD = "not_understood"  # nothing it knows matched the words
    GUARDED = "guarded"  # it would act on what needs the person's go-ahead, or on what cannot be checked first
    UNREACHABLE = "unreachable"  # it could not be asked
    QUESTION = "question"  # it would only answer (a temperature, what is on): words are the model's


@dataclass(frozen=True, slots=True)
class LocalAnswer:
    """An action the home system's own assistant took: what came of it, `speech` what it wrote of it in the
    household's language (never said: for the model, who answers when it failed), and `done` what it acted on, for the
    model (in English)."""

    outcome: Handled
    speech: str = ""
    done: str = ""


@dataclass(frozen=True, slots=True)
class Recognised:
    """An action the home system's own assistant understood, nothing done yet: the words and the language to do it
    with, what it would act on (`done`, for the model, in English), and how long doing it may take (`within_s`: what
    recognising it left of the time the home system is given for both)."""

    text: str
    language: str
    done: str
    within_s: float = field(compare=False)


class ReplyPhase(StrEnum):
    """Where an answer being produced stands."""

    THINKING = "thinking"  # nothing said yet, or tools running between two rounds
    SPEAKING = "speaking"  # its words are coming out to the channel


class Source(StrEnum):
    """What brings a notification."""

    TASK = "task"  # a delegated task ended
    TOOL = "tool"  # a call that went on in the background answered
    ALERT = "alert"  # an alert rang
    MESSAGE = "message"  # a message to pass on
    CONFIRMATION = "confirmation"  # a sensitive action to confirm, or its result


@dataclass(frozen=True, slots=True)
class About:
    """What a notification comes from: `task 3f2a completed`. `status` says how it stands, when that matters to
    whoever reads it: a task `completed`, a call `failed`, a message `undelivered`, a confirmation `done`. `part`
    names which part of it, when it has several: a task's turn."""

    source: Source
    id: str
    status: str = ""
    part: str = ""

    def __str__(self) -> str:
        return " ".join(part for part in (self.source.value, self.id, self.status) if part)

    @property
    def key(self) -> str:
        """What every notification about the same thing shares, whatever its status or part: `task:3f2a`."""
        return f"{self.source.value}:{self.id}"

    def same(self, other: "About") -> bool:
        """Whether `other` is about the same thing and the same part of it, whatever its status."""
        return (self.key, self.part) == (other.key, other.part)


SILENT = "[SILENT]"  # opens an answer with nothing to tell; what follows it is the reason


def silenced(text: str) -> tuple[str, str | None]:
    """A whole answer read for `SILENT`: the words to send, and the reason when it opens with the marker (then nothing
    goes). A closing marker after real words is dropped from them."""
    if text[: len(SILENT)].upper() == SILENT:
        return "", text[len(SILENT) :].strip()
    if text[-len(SILENT) :].upper() == SILENT:
        return text[: -len(SILENT)].strip(), None
    return text, None


@dataclass(frozen=True, slots=True)
class Notification:
    """What Nestor brings into a conversation by itself, as a tool's result comes back to a model: a task ended, an
    alert rang, a message to pass on. It opens a turn as a person's message does, the answer follows, and both
    stay in the conversation's history. `text` gives the facts and what to do; how to answer is the persona's. It may
    go unanswered when there is nothing to tell (a check that found nothing), unless `must_tell`: a message someone
    asked to pass on, a confirmation to ask for, where saying nothing is a failure.

    `thread` is what it continues: an alert that rings again and the tasks started from its turns share one, so that
    what was told in it is read back before the next one is answered, and only what is new is told. `acts`: its turn
    may call tools; a message passed on from someone is only told, whoever decided acts in their own conversation.
    `private`: its content is the person's own (a mail), and this is all that may show of it where others may see (its
    subject, on a locked phone); `None` when nothing in it is private."""

    text: str
    about: About
    must_tell: bool = False
    acts: bool = True
    files: tuple[FileRef, ...] = ()  # what a tool made, to go with the answer
    thread: str | None = None
    seen: tuple[FileRef, ...] = ()  # pictures a tool took, for the model to look at
    private: str | None = None

    def __post_init__(self) -> None:
        if len(self.text) > NOTIFICATION_CHARS:
            half = NOTIFICATION_CHARS // 2
            object.__setattr__(self, "text", f"{self.text[:half]}\n[… cut …]\n{self.text[-half:]}")


@dataclass(frozen=True, slots=True)
class Outgoing:
    """Files that go with a message: to send, and as the journal keeps them (`AssistantTurn.attachments`)."""

    sent: tuple[Attachment, ...] = ()
    kept: tuple["Attached", ...] = ()

    def __add__(self, other: "Outgoing") -> "Outgoing":
        return Outgoing(self.sent + other.sent, self.kept + other.kept)


@dataclass(frozen=True, slots=True)
class Read:
    """What was read of a document: `ref` reads its text with `read_result`; `None` when it has no text (a scan).
    `pages` when the reader counted them (a PDF)."""

    ref: str | None
    pages: int | None = None


@dataclass(frozen=True, slots=True)
class Attached:
    """A file that came with a person's message, as the journal keeps it: stored by content (`blob`), what was
    said in it when it is a recording that could be transcribed, and what was read of it when it is a document."""

    kind: AttachmentKind
    blob: BlobRef
    name: str | None = None
    transcript: str | None = None
    read: Read | None = None


class MentionKind(StrEnum):
    """What a message can name with `@`."""

    PERSON = "person"  # someone of the household
    ROOM = "room"  # a room of the home
    DEVICE = "device"  # something of the home, as its system names it
    EXECUTOR = "executor"  # an executor, to hand work to
    CONNECTION = "connection"  # a connected account (a mailbox, a calendar), to use
    TASK = "task"  # a task of whoever writes, to direct


@dataclass(frozen=True, slots=True, kw_only=True)
class Mentioned:
    """Something a message names as `@handle`, whatever the channel: names people type, never an id. `handle` is the
    one offered, unique for whoever writes; `aliases` are other names it answers to (a person's name, a room's, an
    account's). `label` is how it reads ("Mathilde", "Salon", "mathis@gmail.com"), `detail` what tells it apart (what
    an executor does), `brand` the vendor behind it, when there is one."""

    kind: MentionKind
    id: str  # the person, room, executor or connection it is
    handle: str
    label: str
    aliases: tuple[str, ...] = ()
    detail: str = ""
    brand: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Elsewhere:
    """Another conversation of Nestor's still open: on which surface, with whom (by name; `someone` for whoever nobody
    knows, or whom the turn's speaker may not be told of), and when its last turn was."""

    surface: Surface
    people: tuple[str, ...]
    last: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Situation:
    """Where Nestor speaks in a turn and who is there: every line of the turn's instructions about it comes from here.

    `surface` is where it speaks; `speaker` who speaks to it and how anyone knows, `person` who that is when known.
    `unprompted`: Nestor speaks by itself (a notification), for `told` when it is for someone; on a shared surface its
    speaker is then nobody, since anyone there hears it. `home` says who of the household is home, as this speaker may
    be told; `elsewhere`, its other open conversations; `language`, the one a spoken conversation is in (`None`
    written: the model follows the text)."""

    surface: Surface
    speaker: Speaker
    person: Person | None = None
    unprompted: bool = False
    told: Person | None = None
    home: str | None = None
    elsewhere: tuple[Elsewhere, ...] = ()
    language: Locale | None = None
