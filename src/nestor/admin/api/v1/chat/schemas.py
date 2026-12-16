"""The thread a person has with Nestor on the web, as the admin reads it: its messages; what is sent, the answer as it
is written (with the tools Nestor uses on the way), and how far it was read."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Base64Bytes, BaseModel, Field, field_validator, model_validator

from nestor.admin.api.v1.journal.schemas import AttachmentOut
from nestor.modules.channels import AttachmentKind, Ended, Failed, Part, Working, Written
from nestor.modules.conversation import Attached, Mentioned, MentionKind

FILE_LIMIT = 20_000_000  # what a message may carry, per file (20 MB), as a messaging app takes it


class MentionOut(BaseModel):
    """What a message can name with `@handle`: someone of the household, a room, an executor, a connected account."""

    kind: MentionKind
    handle: str  # written after `@`; any channel reads it
    label: str
    aliases: list[str]  # other names it answers to, as written
    detail: str
    brand: str | None

    @classmethod
    def of(cls, mentioned: Mentioned) -> "MentionOut":
        return cls.model_validate(mentioned, from_attributes=True)


class ChatRole(StrEnum):
    PERSON = "person"  # what the person wrote or said
    ASSISTANT = "assistant"  # what Nestor wrote, an answer or a message of its own
    FAILED = "failed"  # the assistant could not answer


class ChatFileOut(AttachmentOut):
    """A file of a message, as the journal shows it, with the entry that serves it: its bytes at
    `/journal/{position}/attachments/{index}`."""

    position: int

    @classmethod
    def at(cls, position: int, index: int, attached: Attached) -> "ChatFileOut":
        return cls(position=position, **AttachmentOut.of(index, attached).model_dump())


class ChatMessageOut(BaseModel):
    position: int  # in the journal: what `before` and `POST /chat/seen` take
    id: str  # what the answer's stream names it by (`said`, `end`) before it is logged
    at: datetime  # the page sets a time between two moments
    role: ChatRole
    text: str
    files: list[ChatFileOut]
    mentions: list[MentionOut]  # what a person's message names with `@`, as it was when written
    interrupted: bool  # stopped before its end


class ChatUnreadOut(BaseModel):
    session: str  # the thread's session in the journal: its live entries name it
    seen: int  # the position read up to (`POST /chat/seen`)
    unread: int  # Nestor's messages on the web after `seen`, counted up to 100


class ChatThreadOut(BaseModel):
    messages: list[ChatMessageOut]  # a page, oldest first; a turn is never split between two pages
    before: int | None  # pass it as `before` for the page before this one; `None` at the thread's start
    answering: bool  # an answer is being written: `GET /chat/answer` follows it
    unread: ChatUnreadOut


class ChatSeenIn(BaseModel):
    position: int = Field(ge=0)  # the last message the page showed; an earlier one than already seen changes nothing


class ChatFileIn(BaseModel):
    kind: AttachmentKind  # `voice` for a message recorded in the page; the others as the file is
    media_type: str = Field(max_length=255)
    name: str | None = Field(default=None, max_length=255)
    data: Base64Bytes  # sent in base64, decoded once

    @field_validator("data")
    @classmethod
    def _fits(cls, data: bytes) -> bytes:
        if not 0 < len(data) <= FILE_LIMIT:
            raise ValueError(f"a file holds between 1 byte and {FILE_LIMIT // 1_000_000} MB")
        return data


class ChatMessageIn(BaseModel):
    text: str = Field(default="", max_length=32_000)
    files: list[ChatFileIn] = Field(default=[], max_length=10)

    @model_validator(mode="after")
    def _says_something(self) -> "ChatMessageIn":
        if not (self.text.strip() or self.files):
            raise ValueError("write something, or send a file")
        return self


class ChatStreamOut(BaseModel):
    """One line of an answer's stream: first `said`, the message it answers (`id`, the thread's message it becomes);
    then `text` words of the message being written, `end` that message complete (`last`: no other follows; `id`, the
    thread's message it becomes), `working` a tool Nestor began to use (`tool`, and `site`: the public site it reads),
    `failed` the answer broke off, `done` the stream is over."""

    type: Literal["said", "text", "end", "working", "failed", "done"]
    id: str | None = None
    text: str | None = None
    last: bool | None = None
    tool: str | None = None
    site: str | None = None

    @classmethod
    def of(cls, part: Part) -> "ChatStreamOut":
        match part:
            case Written(text):
                return cls(type="text", text=text)
            case Ended(last, answer):
                return cls(type="end", last=last, id=answer)
            case Working(tool, site):
                return cls(type="working", tool=tool, site=site)
            case Failed():
                return cls(type="failed")
