"""Messages the agent passes on between people, not delivered yet."""

from datetime import datetime

from pydantic import BaseModel

from nestor.admin.api.v1.shared import People, PersonRef
from nestor.modules.initiative import MessageRequested


class PassedMessageOut(BaseModel):
    id: str
    to: PersonRef
    text: str
    requested_by: PersonRef | None  # None: the agent's own initiative
    channel: str | None  # a channel asked for
    at: datetime

    @classmethod
    def of(cls, message: MessageRequested, people: People) -> "PassedMessageOut":
        to = people.ref(message.to)
        assert to is not None
        return cls(
            id=message.message_id,
            to=to,
            text=message.text,
            requested_by=people.ref(message.requested_by),
            channel=message.channel,
            at=message.at,
        )


class MessagesOut(BaseModel):
    pending: list[PassedMessageOut]  # not delivered yet: waiting for a channel that takes them
