"""Where and how to deliver a message from Nestor: a pure decision, explained in words.

An answer (a slow tool's result, a task's, a confirmation's) goes back where it was asked, as it was asked: aloud to
what was said aloud while the conversation goes on, whatever the hour or do not disturb (someone is talking with
Nestor there), in writing to what was written. Once a spoken conversation is over, it is written where the person
reads (their `reach`, else their thread on the web); asked where no answer goes back (an admin page), it is written
there too. Unless they asked for it in writing.
Presence decides what is unprompted (an alert, a message passed on), and an answer with nowhere to be written once
its conversation is over: spoken only when the home is sure, written otherwise; an unprompted message for a
conversation still going on goes there:
- the person wants it in writing, or is away → message where they read;
- they are in a room with a satellite → said there; when the home only knows that they are home, by the
  household's main satellite; then a message if nobody reacts;
- they are in a room without a satellite → message;
- quiet hours → nothing spoken, ever; the message still goes in writing (the phone decides how to ring);
- do not disturb in a room → as if it had no satellite: another satellite where the person is, else a message;
- no presence information → message; said aloud only when there is nowhere to write (someone without a phone).

A question said aloud may be answered there without the wake word (`listen`) only where the person is known to be:
the room presence places them in, or the spoken conversation still going on. Elsewhere they answer by waking the
device, or the written follow-up comes.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo

from nestor.core import ContractError
from nestor.core.i18n import Message
from nestor.modules.channels import Address, Channel
from nestor.modules.home import Presence
from nestor.modules.household import Person


@dataclass(frozen=True, slots=True)
class QuietHours:
    start: time
    end: time

    @classmethod
    def parse(cls, text: str) -> "QuietHours":
        """`"22:30-07:30"`; a range may wrap past midnight."""
        try:
            start, end = (time.fromisoformat(part.strip()) for part in text.split("-"))
        except ValueError:
            raise ContractError(f"invalid quiet hours {text!r}, expected 'HH:MM-HH:MM'") from None
        return cls(start, end)

    def contains(self, moment: time) -> bool:
        if self.start <= self.end:
            return self.start <= moment < self.end
        return moment >= self.start or moment < self.end


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    spoken: Address | None
    written: Address | None
    reason: Message  # why, rendered in the reader's language by a Localizer
    listen: bool = False  # said to the person known to be there: the room may be heard for their answer

    @property
    def follow_up(self) -> bool:
        """Spoken first, with somewhere to write: what is unprompted is written there if nobody reacts."""
        return self.spoken is not None and self.written is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class DeliveryPolicy:
    quiet_hours: QuietHours | None = None
    main_room: str | None = None  # where to speak when the home only knows that someone is home
    timezone: str = "UTC"

    def plan(
        self,
        person: Person | None,
        *,
        reach: Address | None,
        channels: Iterable[Channel],
        presence: Presence | None,
        origin: Address | None,
        now: datetime,
        unprompted: bool,
        written: bool = False,
        origin_open: bool = False,
        silenced: Callable[[str], bool] = lambda _room: False,
    ) -> Plan:
        """`reach`: where the person is written to (`Reach.written`); `unprompted`: Nestor brings it by itself, rather
        than answering what someone asked; `origin_open`: the conversation it came from is still going on; `silenced`:
        whether a room is under do not disturb."""
        channels = tuple(channels)
        spoken_ids = {c.channel_id for c in channels if c.spoken}
        heard = {room: Address(c.channel_id, room) for c in channels if c.channel_id in spoken_ids for room in c.rooms}
        quieted = {room for room in heard if silenced(room)}
        satellites = {room: address for room, address in heard.items() if room not in quieted}
        fallback = reach or origin
        local = now.astimezone(ZoneInfo(self.timezone)).time()

        if written:
            return Plan(spoken=None, written=fallback, reason=Message.of("delivery-asked-in-writing"))
        spoken_origin = origin is not None and origin.channel in spoken_ids
        if not unprompted and (answer := self._answer(origin, reach, origin_open=origin_open, spoken=spoken_origin)):
            return answer
        if origin_open and origin is not None:  # an answer, not news: back where they talk, as they talk
            reason = Message.of("delivery-back-in-conversation")
            if spoken_origin:
                return Plan(spoken=origin, written=reach, reason=reason, listen=True)
            return Plan(spoken=None, written=origin, reason=reason)
        if self.quiet_hours and self.quiet_hours.contains(local):
            return Plan(spoken=None, written=reach, reason=Message.of("delivery-quiet-hours"))
        if person is None or presence is None:
            back = origin if origin and origin.channel in spoken_ids and origin.conversation not in quieted else None
            if back is not None and reach is None:  # nowhere to write: said where it came from
                return Plan(spoken=back, written=None, reason=Message.of("delivery-back-in-conversation"))
            return Plan(spoken=None, written=reach or origin, reason=Message.of("delivery-no-presence"))
        if presence.of(person.id).home is False:
            return Plan(spoken=None, written=fallback, reason=Message.of("delivery-away", person=person.name))
        rooms = presence.rooms_where(person.id)
        if rooms:
            here = sorted(r for r in rooms if r in satellites)
            if here:
                return Plan(
                    spoken=satellites[here[0]],
                    written=reach,
                    reason=Message.of("delivery-in-room", person=person.name, room=here[0]),
                    listen=True,
                )
            if hushed := sorted(r for r in rooms if r in quieted):
                return self._hushed(fallback, person, hushed[0])
            return Plan(
                spoken=None, written=fallback, reason=Message.of("delivery-room-without-satellite", person=person.name)
            )
        if presence.of(person.id).home and self.main_room in satellites:
            room = self.main_room
            return Plan(
                spoken=satellites[room],
                written=reach,
                reason=Message.of("delivery-home-main-satellite", person=person.name, room=room),
            )
        if presence.of(person.id).home and self.main_room in quieted:
            return self._hushed(fallback, person, self.main_room)
        return Plan(spoken=None, written=fallback, reason=Message.of("delivery-no-satellite", person=person.name))

    @staticmethod
    def _answer(origin: Address | None, reach: Address | None, *, origin_open: bool, spoken: bool) -> Plan | None:
        """Where an answer goes: where it was asked, as it was asked; once the spoken conversation is over, where the
        person reads. `None` when it has nowhere to go back to (asked aloud, or where none goes back, by someone with
        nowhere to write): then presence decides, as for what is unprompted, quiet hours and do not disturb with it."""
        back = Message.of("delivery-back-in-conversation")
        if origin is not None and not spoken:
            return Plan(spoken=None, written=origin, reason=back)
        if origin is not None and origin_open:
            return Plan(spoken=origin, written=reach, reason=back, listen=True)
        if reach is None:
            return None
        if origin is None:
            return Plan(spoken=None, written=reach, reason=Message.of("delivery-answer-asked-elsewhere"))
        return Plan(spoken=None, written=reach, reason=Message.of("delivery-answer-after-conversation"))

    @staticmethod
    def _hushed(written: Address | None, person: Person, room: str) -> Plan:
        reason = Message.of("delivery-do-not-disturb", person=person.name, room=room)
        return Plan(spoken=None, written=written, reason=reason)
