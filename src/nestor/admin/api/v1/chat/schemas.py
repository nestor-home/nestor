"""The thread a person has with Nestor on the web, as the admin reads it: its messages, what is sent, and how far it was
read. What happens in it as it happens comes on the live stream (`GET /live`)."""

from datetime import datetime
from enum import StrEnum

from pydantic import Base64Bytes, BaseModel, Field, field_validator, model_validator

from nestor.admin.api.v1.journal.schemas import AttachmentOut
from nestor.modules.channels import AttachmentKind, is_emoji
from nestor.modules.conversation import Attached, Mentioned, MentionKind

FILE_LIMIT = 20_000_000  # what a message may carry, per file (20 MB), as a messaging app takes it
MESSAGE_ID = r"^[0-9a-f]{32}$"  # what a page names a message it sends by: a random UUID's 32 hex digits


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


class ChatReactionOut(BaseModel):
    """A reaction under a message, as on a messaging app: one each at most, the person's or Nestor's."""

    by: ChatRole  # `person` or `assistant`
    emoji: str


class ChatQuoteOut(BaseModel):
    """The message a person's message answers, as it was then: the thread scrolls to it by its `id`, when it shows."""

    id: str
    role: ChatRole  # whose it is: `person` or `assistant`
    text: str


class ChatMessageOut(BaseModel):
    position: int  # in the journal: what `before` and `POST /chat/seen` take
    id: str  # what the live stream names it by before it is logged (`received`, `said`, an answer's message)
    at: datetime  # the page sets a time between two moments
    role: ChatRole
    text: str
    files: list[ChatFileOut]
    mentions: list[MentionOut]  # what a person's message names with `@`, as it was when written
    interrupted: bool  # stopped before its end
    reply_to: ChatQuoteOut | None  # what a person's message answers, when they chose a message
    reactions: list[ChatReactionOut]  # in the order they were given


class ChatUnreadOut(BaseModel):
    session: str  # the thread's session in the journal: its live entries name it
    seen: int  # the position read up to (`POST /chat/seen`)
    unread: int  # Nestor's messages on the web after `seen`, counted up to 100


class ChatThreadOut(BaseModel):
    messages: list[ChatMessageOut]  # a page, oldest first; a turn is never split between two pages
    before: int | None  # pass it as `before` for the page before this one; `None` at the thread's start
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
    # given by the page, once for good: sent again (a connection lost on the way), it is taken once; the thread's
    # message takes it as its id
    id: str = Field(pattern=MESSAGE_ID)
    text: str = Field(default="", max_length=32_000)
    files: list[ChatFileIn] = Field(default=[], max_length=10)
    reply_to: int | None = Field(default=None, ge=1)  # the position of the message of the thread it answers

    @model_validator(mode="after")
    def _says_something(self) -> "ChatMessageIn":
        if not (self.text.strip() or self.files):
            raise ValueError("write something, or send a file")
        return self


class ChatSentOut(BaseModel):
    id: str  # the message's, as it was given: the live stream names it so, and so does the thread once it is logged


class ChatReactionIn(BaseModel):
    emoji: str  # one emoji: the caller's reaction, in place of theirs if they had one

    @field_validator("emoji")
    @classmethod
    def _one_emoji(cls, emoji: str) -> str:
        if not is_emoji(emoji):
            raise ValueError("one emoji")
        return emoji
