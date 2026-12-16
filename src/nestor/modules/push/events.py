"""What the journal keeps of notifications: the devices that take them, and each notification that rang, never its
words (the message it stands for is in the journal already)."""

from nestor.core import Event, PersonId


class PushSubscribed(Event, event_type="push.subscribed"):
    """An account turned notifications on for a device: Nestor's messages on its person's thread ring there."""

    account_id: str
    subscription_id: str
    label: str


class PushUnsubscribed(Event, event_type="push.unsubscribed"):
    """Its account turned notifications off for a device."""

    account_id: str
    subscription_id: str
    label: str


class PushExpired(Event, event_type="push.expired"):
    """The device's push service takes no more notifications for it (404, 410): it is forgotten, and turned on again
    from the device."""

    account_id: str
    subscription_id: str
    label: str


class PushSent(Event, event_type="push.sent"):
    """A message of Nestor's on a person's thread (`answer`, the id of its `conversation.turn.assistant`) rang on
    their devices: `reached` those whose push service took it, `failed` those whose push service did not."""

    person: PersonId
    account_id: str
    answer: str
    reached: tuple[str, ...]
    failed: tuple[str, ...] = ()
