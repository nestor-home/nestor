"""Values exchanged with channels: where a message comes from, who sent it, what it carries."""

import codecs
import mimetypes
import posixpath
import unicodedata
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum

from nestor.core import ContractError, PersonId, SessionId, new_id, utc_now
from nestor.core.i18n import Locale
from nestor.modules.identity import Heard


class Signal(Enum):
    """What a surface shows of a turn without a word (`Reply`, `Surface.signals`): a gesture, a short sound, "typing…",
    as the channel can. Every word to a person is the assistant's: when none is needed or possible, the surface signals.
    Not a string, so that a reply's text chunks are never taken for one."""

    HEARD = "heard"  # the turn was heard and the assistant is at work on it (again, when its first words are slow)
    DONE = "done"  # a quick action was done, and nothing is said of it
    FAILED = "failed"  # the assistant could not answer


@dataclass(frozen=True, slots=True)
class Working:
    """The assistant began using a tool, between two messages of its answer: what a surface that shows it at work says
    of it ("searching…", the site it reads). Nothing private: the tool's name, and `site`, the public site the call
    reads, when its tool says one (`Tool.site`)."""

    tool: str
    site: str | None = None


LONGEST_SILENCE_S = 7 * 24 * 3600.0  # what a channel may set as the silence that ends a conversation, at most


class Medium(StrEnum):
    """How a turn travels, typed or said: it decides the answer's form (length, no Markdown when
    spoken), and how long a conversation lasts without a turn. A channel may carry both (a satellite
    with a screen and a microphone)."""

    SPOKEN = "spoken"
    WRITTEN = "written"

    @property
    def conversation_ends_after_s(self) -> float:
        """The silence after which the next turn opens a new conversation, unless a channel says otherwise.

        Spoken: 5 minutes, Home Assistant Assist's timeout; people speak in the moment and walk away.
        Written: 4 hours; a message chat is picked up again later in the day (after a meeting, after
        lunch), as a messaging thread is. A night's sleep is longer, so the next morning opens a new
        conversation without any clock rule.
        """
        return 300.0 if self is Medium.SPOKEN else 4 * 3600.0


@dataclass(frozen=True, slots=True)
class Address:
    """A conversation on a channel: `telegram:123456789`, `voice:living-room`.

    `channel` is the configured channel name, not the adapter kind: two Telegram bots are two channels.
    """

    channel: str
    conversation: str

    def __str__(self) -> str:
        return f"{self.channel}:{self.conversation}"

    @classmethod
    def parse(cls, text: str) -> "Address":
        channel, sep, conversation = text.partition(":")
        if not (sep and channel and conversation):
            raise ContractError(f"invalid address {text!r}, expected 'channel:conversation'")
        return cls(channel, conversation)

    @property
    def session(self) -> SessionId:
        """One session per conversation, whoever speaks in it (a group chat is one session)."""
        return SessionId(str(self))


@dataclass(frozen=True, slots=True, kw_only=True)
class Exchange:
    """Where an effect belongs in the dialogue, as Home Assistant's Assist counts it.

    `conversation_id` groups the turns of one session that follow each other closely: it ends after a
    while without any (`Channel.conversation_ends_after_s`). `turn_id` is one message and all it caused (tool
    calls, memories, tasks, the reply), or one unprompted message.
    """

    conversation_id: str
    turn_id: str


@dataclass(frozen=True, slots=True)
class Sender:
    """The author as the channel knows them; the runtime maps `id` to a person of the household through their accounts,
    unless the channel signed the person in itself and names them (`person`: the web)."""

    id: str
    name: str | None = None
    person: PersonId | None = None


def base_type(media_type: str) -> str:
    """A media type without its parameters, lower-cased: `text/plain; charset=utf-8` is `text/plain`."""
    return media_type.split(";")[0].strip().lower()


def plain_name(name: str | None, media_type: str) -> str:
    """The name a person sees a file by: its own, without any folder (it may be written in one), else its kind with
    its type's extension (`file.pdf`, `image.png`)."""
    plain = posixpath.basename((name or "").replace("\\", "/")).strip(" .")
    base = base_type(media_type)
    return plain or f"{AttachmentKind.of(base)}{mimetypes.guess_extension(base) or ''}"


def unique_name(name: str, taken: Collection[str]) -> str:
    """`name`, or `name (2)`, `name (3)`… when it is taken."""
    stem, extension = posixpath.splitext(name)
    found, n = name, 2
    while found in taken:
        found, n = f"{stem} ({n}){extension}", n + 1
    return found


class AttachmentKind(StrEnum):
    """What a file sent along a message is, as the person meant it."""

    IMAGE = "image"
    VOICE = "voice"  # a message recorded to be listened to, in place of typing
    AUDIO = "audio"  # an audio file (music, a recording)
    FILE = "file"  # anything else (a PDF, a spreadsheet)

    @classmethod
    def of(cls, media_type: str) -> "AttachmentKind":
        """What a file made by Nestor is, from its type: a picture, an audio file, or another file."""
        base = base_type(media_type)
        return cls.IMAGE if base in IMAGE_TYPES else cls.AUDIO if base.startswith("audio/") else cls.FILE


IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})  # what models and browsers show


@dataclass(frozen=True, slots=True, kw_only=True)
class Attachment:
    """A file sent with a message, or with an answer: its bytes, as the channel received or will send them."""

    kind: AttachmentKind
    data: bytes = field(repr=False)
    media_type: str
    name: str | None = None

    @property
    def file_name(self) -> str:
        """The name a person sees it by (`plain_name`)."""
        return plain_name(self.name, self.media_type)


@dataclass(frozen=True, slots=True)
class Quoted:
    """The message another one answers, as it was when it was answered (as a messaging app quotes it): its id, its
    words, and whose they are, `None` for the assistant's."""

    id: str
    text: str
    person: PersonId | None = None


EMOJI_LENGTH = 16  # code points of one emoji at most: a family, a flag, skin tones and their joiners


def is_emoji(text: str) -> bool:
    """Whether `text` is one emoji, as a reaction takes it: a few symbols with their modifiers and joiners, no letter
    nor space."""
    if not 0 < len(text) <= EMOJI_LENGTH or text.isascii():
        return False
    kinds = [unicodedata.category(c) for c in text]
    return not any(k[0] in "LZ" or k == "Cc" for k in kinds) and any(k in ("So", "Po", "Sm", "Sk", "Me") for k in kinds)


@dataclass(frozen=True, slots=True, kw_only=True)
class InboundMessage:
    """A message to the assistant. `sender` is the account the channel authenticated; `None` on a shared device (a
    satellite), which vouches for the place only: whoever is there may speak. `heard` is what their voice told,
    when it was said and voices are recognised. `aside`: heard in a room where the conversation stayed open after an
    answer, it may be people talking to each other rather than to the assistant. `text` may be empty when `attachments`
    carry the message (a photo without a caption, a voice message). `device`: which of the channel's devices at the
    address heard it or had it typed on (a satellite of the room): the turn's surface (`Channel.surface`). `language`:
    of the household's, the one its transcription heard it said in, when it says one."""

    address: Address
    sender: Sender | None
    text: str
    medium: Medium = Medium.WRITTEN  # typed or said: the answer takes the same way
    attachments: tuple[Attachment, ...] = ()
    heard: Heard | None = None
    aside: bool = False
    device: str | None = None
    language: Locale | None = None
    replies_to: Quoted | None = None  # the message of the conversation it answers, when the person chose one
    id: str = field(default_factory=new_id)
    at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True, slots=True, kw_only=True)
class Surface:
    """Where and how the assistant speaks in a turn, as its channel describes it (`Channel.surface`): what the agent
    needs to know to write for it, and to tell its conversations apart.

    `name` is what a person calls it ("Reachy", "Bot Mathis"); `room`, the room it is in when it is a device
    of the home; `shared`, anyone at home may use it, so it vouches for the place, never for a person. `abilities`,
    `tools` and `state` are short English phrases for the model: what it can do (speak aloud, show text, move its
    head), the names of the tools the devices there offer this turn, how it stands now (listening). `signals` are
    those it shows (`Signal`): a quick action is done without a word only where it can show it was done. `style` says
    how to write for it, `sends` the attachments it can deliver, `reacts` whether reactions show under its messages,
    `conversation_ends_after_s` its own silence that ends a conversation (`None`: the medium's)."""

    name: str
    medium: Medium
    room: str | None = None
    shared: bool = False
    abilities: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    state: tuple[str, ...] = ()
    signals: frozenset[Signal] = frozenset()
    style: str = ""
    sends: frozenset[AttachmentKind] = frozenset()
    reacts: bool = False
    conversation_ends_after_s: float | None = None

    @classmethod
    def bare(cls, address: Address, medium: Medium) -> "Surface":
        """A channel nothing more is known of: named after it."""
        return cls(name=address.channel, medium=medium)

    @property
    def ends_after_s(self) -> float:
        """The silence after which the next turn on it opens a new conversation."""
        return self.conversation_ends_after_s or self.medium.conversation_ends_after_s


# what a channel can deliver, as the model is told
SENDS: dict[AttachmentKind, str] = {
    AttachmentKind.IMAGE: "send pictures",
    AttachmentKind.VOICE: "send voice messages",
    AttachmentKind.AUDIO: "send audio files",
    AttachmentKind.FILE: "send files",
}


# what a channel announces when it does not know: the file is identified by its content and its name instead
UNKNOWN_TYPES = frozenset(
    {"", "application/octet-stream", "application/binary", "binary/octet-stream", "application/x-binary"}
)
PDF = "application/pdf"
# Python's own table of extensions, the same on every machine (the system's files name `.ts` a Qt translation on Linux)
_BY_NAME = mimetypes.MimeTypes()
SNIFFED = 4096  # bytes looked at to tell a file's type
_MAGIC = (  # what the first bytes of a file show it is
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
)


def identified(media_type: str, name: str | None, data: bytes, *, reads: Callable[[str], bool]) -> str:
    """What a file is: `media_type`, as its channel announced it, unless that says nothing (`application/octet-stream`);
    then what its content shows (a picture, a PDF, text), text typed by its name when `reads` reads that type as text
    (`.json`), and what its name says for the rest."""
    if base_type(media_type) not in UNKNOWN_TYPES:
        return media_type
    head = data[:SNIFFED]
    if found := next((kind for magic, kind in _MAGIC if head.startswith(magic)), None):
        return found
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if b"%PDF-" in head[:1024]:  # readers accept a few bytes before the header
        return PDF
    named = _BY_NAME.guess_type(name, strict=False)[0] if name else None
    if _text(head):  # a name types it only as text: a `.ts` source is no MPEG stream, a `.pdf` of text is no PDF
        return named if named is not None and named != PDF and reads(named) else "text/plain"
    return named or "application/octet-stream"


def _text(head: bytes) -> bool:
    """Whether the first bytes of a file are text: UTF-8 without a NUL byte, a character cut at the end allowed."""
    if not head or b"\x00" in head:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)
    except UnicodeDecodeError:
        return False
    return True
