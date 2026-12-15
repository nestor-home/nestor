"""Where a message of Nestor's goes: an answer where it was asked; what is unprompted by presence, satellites, quiet
hours and written requests."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import pytest

from nestor.core import ContractError, PersonId
from nestor.core.i18n import Message
from nestor.modules.channels import Address, Medium
from nestor.modules.home import Granularity, Presence, Whereabouts
from nestor.modules.household import Person
from nestor.modules.initiative import DeliveryPolicy, Plan, QuietHours
from nestor.testing.channels import InMemoryChannel

TELEGRAM = Address("telegram", "42")
MATHIS = Person(id=PersonId("mathis"), name="Mathis", reach=TELEGRAM)
NOON = datetime(2026, 10, 30, 11, 0, tzinfo=UTC)  # 12:00 in Paris
NIGHT = datetime(2026, 10, 30, 23, 30, tzinfo=UTC)  # 00:30 in Paris


class Satellite(InMemoryChannel):
    media = frozenset({Medium.SPOKEN})

    def __init__(self, channel_id: str, room: str) -> None:
        super().__init__(channel_id)
        self.room = room


CHANNELS = [Satellite("voice", "salon"), Satellite("voice-bureau", "bureau"), InMemoryChannel("telegram")]
POLICY = DeliveryPolicy(quiet_hours=QuietHours.parse("22:30-07:30"), main_room="salon")


def plan(
    presence: Presence | None,
    *,
    origin: Address | None = None,
    now: datetime = NOON,
    unprompted: bool = True,
    **kwargs: Any,
) -> Plan:
    return POLICY.plan(
        MATHIS,
        reach=TELEGRAM,
        channels=CHANNELS,
        presence=presence,
        origin=origin,
        now=now,
        unprompted=unprompted,
        **kwargs,
    )


def at(
    granularity: Granularity, *, home: bool | None, room: str | None = None, occupied: Iterable[str] = ()
) -> Presence:
    return Presence(
        granularity=granularity,
        people={MATHIS.id: Whereabouts(home=home, room=room)},
        occupied_rooms=frozenset(occupied),
    )


def test_in_a_room_with_a_satellite_it_is_said_there_then_written_if_unanswered() -> None:
    result = plan(at(Granularity.PERSON_ROOM, home=True, room="bureau"))
    assert (result.spoken, result.written, result.follow_up) == (Address("voice-bureau", "bureau"), TELEGRAM, True)
    assert result.reason == Message.of("delivery-in-room", person="Mathis", room="bureau")
    assert result.listen, "presence places them there: the room may be heard for their answer"


def test_home_without_room_sensors_uses_the_main_satellite() -> None:
    result = plan(at(Granularity.HOME, home=True))
    assert result.spoken == Address("voice", "salon") and result.written == TELEGRAM
    assert result.reason == Message.of("delivery-home-main-satellite", person="Mathis", room="salon")
    assert not result.listen, "maybe not in that room: they answer by waking it, or the message follows"


def test_alone_at_home_with_occupancy_sensors_the_occupied_room_is_used() -> None:
    assert plan(at(Granularity.OCCUPIED_ROOMS, home=True, occupied={"bureau"})).spoken == Address(
        "voice-bureau", "bureau"
    )


def test_occupied_rooms_without_any_satellite_mean_a_message() -> None:
    result = plan(at(Granularity.OCCUPIED_ROOMS, home=True, occupied={"cuisine"}))
    assert (result.spoken, result.written) == (None, TELEGRAM)


def test_away_means_a_message() -> None:
    result = plan(at(Granularity.HOME, home=False))
    assert (result.spoken, result.written, result.reason) == (
        None,
        TELEGRAM,
        Message.of("delivery-away", person="Mathis"),
    )


def test_unknown_whereabouts_and_no_main_satellite_mean_a_message() -> None:
    policy = DeliveryPolicy()
    result = policy.plan(
        MATHIS,
        reach=TELEGRAM,
        channels=CHANNELS,
        presence=at(Granularity.HOME, home=None),
        origin=None,
        now=NOON,
        unprompted=True,
    )
    assert (result.spoken, result.written) == (None, TELEGRAM)


def test_nothing_unprompted_is_ever_spoken_in_the_quiet_hours() -> None:
    for presence in (at(Granularity.HOME, home=True), at(Granularity.PERSON_ROOM, home=True, room="bureau")):
        night = plan(presence, now=NIGHT, origin=Address("voice", "salon"))
        assert (night.spoken, night.written) == (None, TELEGRAM)
        assert night.reason == Message.of("delivery-quiet-hours")


def test_an_answer_goes_back_where_the_conversation_goes_on_as_it_was_asked_whatever_the_hour() -> None:
    """Asked aloud, answered aloud; asked in writing, answered there: an answer is not news, at night either."""
    salon, web = Address("voice", "salon"), Address("web", "x")
    for presence in (None, at(Granularity.PERSON_ROOM, home=True, room="bureau")):
        for now in (NOON, NIGHT):
            aloud = plan(presence, now=now, origin=salon, origin_open=True, unprompted=False)
            assert (aloud.spoken, aloud.written, aloud.listen) == (salon, TELEGRAM, True), (presence, now)
            typed = plan(presence, now=now, origin=web, origin_open=True, unprompted=False)
            assert (typed.spoken, typed.written) == (None, web), (presence, now)
            assert aloud.reason == typed.reason == Message.of("delivery-back-in-conversation")
    asked = plan(None, origin=salon, origin_open=True, written=True, unprompted=False)
    assert (asked.spoken, asked.written) == (None, TELEGRAM), "unless they asked for it in writing"


def test_an_answer_never_follows_presence_once_its_conversation_is_over() -> None:
    """Asked in writing, it is written there; asked aloud, where the person reads; asked where no answer goes back,
    written to them. Wherever presence puts them meanwhile."""
    salon, web = Address("voice", "salon"), Address("web", "x")
    in_bureau = at(Granularity.PERSON_ROOM, home=True, room="bureau")
    for presence in (None, in_bureau):
        typed = plan(presence, origin=web, unprompted=False)
        assert (typed.spoken, typed.written) == (None, web), presence
        said = plan(presence, origin=salon, unprompted=False)
        assert (said.spoken, said.written) == (None, TELEGRAM), presence
        assert said.reason == Message.of("delivery-answer-after-conversation")
        elsewhere = plan(presence, unprompted=False)
        assert (elsewhere.spoken, elsewhere.written) == (None, TELEGRAM), presence


def test_an_answer_for_someone_with_nowhere_to_write_finds_them_as_what_is_unprompted() -> None:
    """Its conversation over, or asked where none goes back (the admin, a task's reminder), it goes where presence
    places them; never aloud in the quiet hours nor where do not disturb holds."""
    grandma = Person(id=PersonId("mamie"), name="Mamie")
    salon, bureau = Address("voice", "salon"), Address("voice-bureau", "bureau")

    def answer(presence: Presence | None, *, now: datetime = NOON, **kwargs: Any) -> Plan:
        return POLICY.plan(
            grandma, reach=None, channels=CHANNELS, presence=presence, now=now, unprompted=False, **kwargs
        )

    def where(room: str | None) -> Presence:
        return Presence(granularity=Granularity.PERSON_ROOM, people={grandma.id: Whereabouts(home=True, room=room)})

    for origin in (salon, None):
        assert answer(where("bureau"), origin=origin).spoken == bureau, origin
        assert answer(where(None), origin=origin).spoken == salon, f"the main satellite ({origin})"
        night = answer(where("salon"), origin=origin, now=NIGHT)
        assert (night.spoken, night.written, night.reason) == (None, None, Message.of("delivery-quiet-hours"))
        hushed = answer(where("salon"), origin=origin, silenced=lambda room: room == "salon")
        assert hushed.spoken is None and hushed.reason == Message.of(
            "delivery-do-not-disturb", person="Mamie", room="salon"
        ), origin
    assert answer(None, origin=salon).spoken == salon, "nothing tells where they are: back where it was asked"
    assert answer(None, origin=salon, silenced=lambda room: room == "salon").spoken is None


def test_a_written_request_is_always_written() -> None:
    result = plan(at(Granularity.PERSON_ROOM, home=True, room="salon"), written=True)
    assert (result.spoken, result.written) == (None, TELEGRAM)


def test_without_presence_it_is_written_once_the_conversation_is_over() -> None:
    later = plan(None, origin=Address("voice", "salon"))
    assert (later.spoken, later.written) == (None, TELEGRAM)
    stranger = POLICY.plan(
        None, reach=None, channels=CHANNELS, presence=None, origin=Address("web", "x"), now=NOON, unprompted=True
    )
    assert (stranger.spoken, stranger.written) == (None, Address("web", "x"))


def test_without_presence_someone_with_nowhere_to_write_is_told_aloud() -> None:
    grandma = Person(id=PersonId("mamie"), name="Mamie")
    found = POLICY.plan(
        grandma,
        reach=None,
        channels=CHANNELS,
        presence=None,
        origin=Address("voice", "salon"),
        now=NOON,
        unprompted=True,
    )
    assert (found.spoken, found.written, found.listen) == (Address("voice", "salon"), None, False)


@pytest.mark.parametrize(
    ("hours", "inside", "outside"),
    [("22:30-07:30", "23:00", "12:00"), ("13:00-14:00", "13:30", "14:00")],
)
def test_quiet_hours_may_wrap_past_midnight(hours: str, inside: str, outside: str) -> None:
    from datetime import time

    quiet = QuietHours.parse(hours)
    assert quiet.contains(time.fromisoformat(inside)) and not quiet.contains(time.fromisoformat(outside))


def test_malformed_quiet_hours_are_refused() -> None:
    with pytest.raises(ContractError, match="HH:MM-HH:MM"):
        QuietHours.parse("tard")


def test_one_voice_channel_may_serve_several_rooms() -> None:
    class Gateway(InMemoryChannel):
        media = frozenset({Medium.SPOKEN})

        @property
        def rooms(self) -> frozenset[str]:
            return frozenset({"cuisine", "bureau"})

    presence = at(Granularity.PERSON_ROOM, home=True, room="cuisine")
    result = POLICY.plan(
        MATHIS, reach=TELEGRAM, channels=[Gateway("voice")], presence=presence, origin=None, now=NOON, unprompted=True
    )
    assert result.spoken == Address("voice", "cuisine")


def test_a_main_satellite_nobody_is_connected_to_means_a_message() -> None:
    class Offline(InMemoryChannel):
        media = frozenset({Medium.SPOKEN})

        @property
        def rooms(self) -> frozenset[str]:
            return frozenset()

    result = POLICY.plan(
        MATHIS,
        reach=TELEGRAM,
        channels=[Offline("voice")],
        presence=at(Granularity.HOME, home=True),
        origin=None,
        now=NOON,
        unprompted=True,
    )
    assert (result.spoken, result.written) == (None, TELEGRAM)


def test_a_room_under_do_not_disturb_is_a_room_without_a_satellite() -> None:
    """Another satellite where the person is, else in writing; the main satellite is skipped too."""
    hushed = lambda room: room == "salon"  # noqa: E731
    elsewhere = Presence(
        granularity=Granularity.OCCUPIED_ROOMS,
        people={MATHIS.id: Whereabouts(home=True)},
        occupied_rooms=frozenset({"salon", "bureau"}),
    )
    assert plan(elsewhere, silenced=hushed).spoken == Address("voice-bureau", "bureau")
    in_salon = plan(at(Granularity.PERSON_ROOM, home=True, room="salon"), silenced=hushed)
    only_home = plan(at(Granularity.HOME, home=True), silenced=hushed)
    for written in (in_salon, only_home):
        assert (written.spoken, written.written, written.listen) == (None, TELEGRAM, False)
        assert written.reason == Message.of("delivery-do-not-disturb", person="Mathis", room="salon")
    over = plan(None, origin=Address("voice", "salon"), silenced=hushed)
    assert (over.spoken, over.written) == (None, TELEGRAM)


def test_a_spoken_conversation_going_on_under_do_not_disturb_still_hears_its_answers() -> None:
    """Someone woke the satellite and talks with Nestor there: what comes back to that conversation (a slow tool, a
    task) answers them, it is not unprompted."""
    hushed = lambda room: room == "salon"  # noqa: E731
    salon = Address("voice", "salon")
    for presence in (None, at(Granularity.PERSON_ROOM, home=True, room="salon")):
        going_on = plan(presence, origin=salon, origin_open=True, silenced=hushed, unprompted=False)
        assert going_on.spoken == salon, presence
