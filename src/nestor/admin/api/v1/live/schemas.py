"""What the live stream sends (`GET /live`): one event per Server-Sent Event, as JSON, named by its `type`. Those read
from the journal (an entry, a message, a reaction) carry its position as their `id`, where the stream resumes
(`Last-Event-ID`); the others say how things stand now, and a page that comes back hears them again: what the agent
does, whether Nestor is writing in the thread, how far it was read."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, RootModel

from nestor.admin.api.v1.agent.schemas import AgentActivityOut
from nestor.admin.api.v1.chat.schemas import ChatMessageOut, ChatRole
from nestor.admin.api.v1.journal.schemas import JournalItem


class LiveHelloOut(BaseModel):
    """First, on every connection: what stands now follows (the agent, whether Nestor writes, the thread's unread),
    then everything as it happens. `stream`: what the page tells whether the thread is in front of the person by
    (`PUT /live/{stream}/viewing`), when the caller has a thread; `resumed`: it goes on after `Last-Event-ID`, nothing
    logged since was missed; else it starts after `position`, the journal's position now, and a thread read at an
    earlier one is read again (`ChatThreadOut.position`)."""

    type: Literal["hello"] = "hello"
    stream: str | None
    resumed: bool
    position: int  # what it brings is what the journal logs after it


class LiveActivityOut(BaseModel):
    """What the agent is doing, once at the start then on every change (with `agent.read`)."""

    type: Literal["activity"] = "activity"
    activity: AgentActivityOut


class LiveItemOut(BaseModel):
    """A new entry of the journal the caller may read, as the list shows it (with `journal.read.*`)."""

    type: Literal["item"] = "item"
    item: JournalItem


class LiveMessageOut(BaseModel):
    """A message of the caller's thread, as it is logged, whole: one they sent on any of their devices (the page that
    sent it knows it by its id), or one of Nestor's, with its files."""

    type: Literal["message"] = "message"
    message: ChatMessageOut


class LiveReactionOut(BaseModel):
    """A reaction given or taken away in the caller's thread, by them or by Nestor: `by`'s reaction to the message
    `message` (its id) is now `emoji`, none when `None`."""

    type: Literal["reaction"] = "reaction"
    message: str
    by: ChatRole  # `person` or `assistant`
    emoji: str | None


class LiveTypingOut(BaseModel):
    """Whether Nestor is writing in the thread, as on a messaging app: nothing of an answer shows before it is sent,
    each of its messages then comes whole (`message`). `tool`: what it began to use on the way, and `site`, the public
    site it reads. Stopped or cut short by a newer message, an answer being written is abandoned: it only stops."""

    type: Literal["typing"] = "typing"
    typing: bool
    tool: str | None
    site: str | None


class LiveReadOut(BaseModel):
    """How far the caller read their thread (`seen`, a position), and Nestor's messages there since (`unread`, counted
    up to 100): at the start, when it moves (read on another device too) and when Nestor writes. The only source of
    the unread count."""

    type: Literal["read"] = "read"
    seen: int
    unread: int


LiveEvent = Annotated[
    LiveHelloOut | LiveActivityOut | LiveItemOut | LiveMessageOut | LiveReactionOut | LiveTypingOut | LiveReadOut,
    Field(discriminator="type"),
]


class LiveEventOut(RootModel[LiveEvent]):
    """One event of the live stream, the `data` of a Server-Sent Event."""


class LiveViewingIn(BaseModel):
    # the thread is in front of the person on this page: shown, and the page visible; said again while it is (it holds
    # 45 s), false as soon as it is not
    viewing: bool
