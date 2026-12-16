"""Events of unprompted messages: every decision with its reason, and how each ended: delivered, withheld (nothing to
tell) or failed; and the do-not-disturb periods that keep them from rooms."""

from datetime import datetime
from enum import StrEnum

from nestor.core import Event, PersonId
from nestor.core.i18n import Message
from nestor.modules.channels import Address
from nestor.modules.conversation import About


class Delivered(Event, event_type="initiative.delivered"):
    address: Address
    about: About  # why the agent spoke up: `task 3f2a1c completed`
    person: PersonId | None = None
    follow_up: bool = False  # written after what was said aloud got no reaction


class DeliveryWithheld(Event, event_type="initiative.withheld"):
    """The agent did what the notification asked and had nothing to tell (a check that found nothing): nothing was
    sent, `reason` says why in its words. The notification is done: it is never brought back."""

    address: Address  # where it would have gone
    about: About
    person: PersonId | None = None
    reason: str = ""


class Undelivered(StrEnum):
    """Why nothing took a notification."""

    NOWHERE = "nowhere"  # no place to say it nor to write it: it is never brought back, nothing piles up for later
    NOT_TAKEN = "not_taken"  # the places tried could not take it, or the model could not write it for them


class DeliveryFailed(Event, event_type="initiative.undeliverable"):
    """Nowhere took it (`reason`): no place to say nor write it, or none of those tried could (no channel could, the
    model could not write it, or it wrote nothing where it had to tell)."""

    about: About
    reason: Undelivered
    tried: tuple[Address, ...]
    person: PersonId | None = None


class DeliveryConsidered(Event, event_type="initiative.considered"):
    """The delivery decision and its reason: what answers "why did it speak to me?"."""

    about: About
    reason: Message
    spoken: Address | None = None
    written: Address | None = None
    person: PersonId | None = None
    listen: bool = False  # said aloud to the person known to be there: the room may be heard for the answer


class DoNotDisturbEnd(StrEnum):
    ENDED = "ended"  # someone ended it
    EXPIRED = "expired"  # its time came


class DoNotDisturbStarted(Event, event_type="initiative.do_not_disturb.started"):
    do_not_disturb_id: str
    rooms: tuple[str, ...]  # empty: the whole home
    until: datetime
    by: PersonId | None = None


class DoNotDisturbEnded(Event, event_type="initiative.do_not_disturb.ended"):
    do_not_disturb_id: str
    reason: DoNotDisturbEnd
    by: PersonId | None = None
