"""What the live stream sends (`GET /live`): one event per Server-Sent Event, as JSON, named by its `type`. Those read
from the journal (an entry, a message, a reaction) carry its position as their `id`, where the stream resumes
(`Last-Event-ID`); the others say how things stand now, and a page that comes back hears them again: what the agent
does, whether Nestor is writing in the thread, how far it was read."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, RootModel

from nestor.admin.api.v1.agent.schemas import AgentActivityOut
from nestor.admin.api.v1.chat.schemas import ChatMessageOut, ChatRole, ChatUnreadOut
from nestor.admin.api.v1.journal.schemas import JournalItem
from nestor.modules.channels import AttachmentKind


class LiveHelloOut(BaseModel):
    """First, on every connection: what stands now follows (the agent, whether Nestor writes, the thread's unread),
    then everything as it happens. `stream`: what the page tells whether the thread is in front of the person by
    (`PUT /live/{stream}/viewing`), when the caller has a thread; `resumed`: it goes on after `Last-Event-ID`, nothing
    logged since was missed; else the page reads again what it shows."""

    type: Literal["hello"] = "hello"
    stream: str | None
    resumed: bool


class LiveActivityOut(BaseModel):
    """What the agent is doing, once at the start then on every change (with `agent.read`)."""

    type: Literal["activity"] = "activity"
    activity: AgentActivityOut


class LiveItemOut(BaseModel):
    """A new entry of the journal the caller may read, as the list shows it (with `journal.read.*`)."""

    type: Literal["item"] = "item"
    item: JournalItem


class LiveMessageOut(BaseModel):
    """A message of the caller's thread, logged or changed (files attached to an answer): the thread's message of the
    same id takes its place."""

    type: Literal["message"] = "message"
    message: ChatMessageOut


class LiveReactionOut(BaseModel):
    """A reaction given or taken away in the caller's thread, by them or by Nestor: `by`'s reaction to the message
    `message` (its id) is now `emoji`, none when `None`."""

    type: Literal["reaction"] = "reaction"
    message: str
    by: ChatRole  # `person` or `assistant`
    emoji: str | None


class LiveFileOut(BaseModel):
    kind: AttachmentKind
    media_type: str
    name: str | None


class LiveReceivedOut(BaseModel):
    """A message the person sent on one of their devices was taken, under the id that device gave it: logged once its
    turn opens."""

    type: Literal["received"] = "received"
    id: str
    text: str
    at: datetime
    files: list[LiveFileOut]


class LiveTypingOut(BaseModel):
    """Whether Nestor is writing in the thread, as on a messaging app: nothing of an answer shows before it is sent,
    each of its messages then comes whole (`message`). `tool`: what it began to use on the way, and `site`, the public
    site it reads. Stopped or cut short by a newer message, an answer being written is abandoned: it only stops."""

    type: Literal["typing"] = "typing"
    typing: bool
    tool: str | None
    site: str | None


class LiveReadOut(BaseModel):
    """How far the caller read their thread, and what Nestor wrote there since: at the start, when it moves (read on
    another device too) and when Nestor writes."""

    type: Literal["read"] = "read"
    unread: ChatUnreadOut


LiveEvent = Annotated[
    LiveHelloOut
    | LiveActivityOut
    | LiveItemOut
    | LiveMessageOut
    | LiveReactionOut
    | LiveReceivedOut
    | LiveTypingOut
    | LiveReadOut,
    Field(discriminator="type"),
]


class LiveEventOut(RootModel[LiveEvent]):
    """One event of the live stream, the `data` of a Server-Sent Event."""


class LiveViewingIn(BaseModel):
    viewing: bool  # the thread is in front of the person on this page: shown, and the page visible
