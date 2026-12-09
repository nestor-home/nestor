"""`look`: the agent looks through a camera, in the room it is spoken to through a satellite for whoever is there,
elsewhere for a person who may see that room and asks from their account; the picture goes to the model only, and
the camera's own rules decide whether it films."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest

from nestor.core import PersonId, utc_now
from nestor.modules.accounts import Account, Role
from nestor.modules.channels import Address
from nestor.modules.cognition.tools import Made, ToolContext, ToolFailed
from nestor.modules.identity import Identified, Speaker
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    VIDEO_CAPTURE,
    DeclaredCapability,
    Device,
    LookTools,
    Manifest,
    MediaAccess,
    MediaSessions,
    Pairing,
)
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog
from nestor.testing.satellites import SOFTWARE, FilmingRelay, pair_by_code

CAMERA = Manifest(Device("camera-salon", "pi", "salon"), (DeclaredCapability(VIDEO_CAPTURE),), software=SOFTWARE)
JPEG = b"\xff\xd8 the living room \xff\xd9"
MATHIS, LEA = PersonId("mathis"), PersonId("lea")


class Accounts:
    """Mathis owns the household, Léa is a member."""

    def of_person(self, person: PersonId) -> Account | None:
        role = {MATHIS: Role.OWNER, LEA: Role.MEMBER}.get(person)
        return Account(id=f"a-{person}", login=person, role=role, person=person, created_at=utc_now()) if role else None


WRITING = Address("telegram", "mathis")
SALON = Address("satellites", "salon")  # a satellite of the living room


def asked(
    person: PersonId | None, by: Identified = Identified.ACCOUNT, at: Address = WRITING, *, opened: bool = True
) -> ToolContext:
    """`opened`: someone speaking there opened the turn, rather than Nestor bringing something by itself."""
    return ToolContext(address=at, speaker=Speaker(person, by), asked=opened)


@asynccontextmanager
async def home(*, camera: bool = True) -> AsyncGenerator[tuple[LookTools, Pairing, FilmingRelay]]:
    journal = Journal(MemoryEventLog())
    pairing = Pairing(journal)
    relay = FilmingRelay(JPEG)
    async with pairing:
        if camera:
            await pair_by_code(pairing, CAMERA)
        media = MediaSessions(journal, pairing, relay, MemoryBlobStore())
        yield LookTools(media, Accounts(), rooms_on=frozenset({SALON.channel})), pairing, relay


async def test_someone_who_may_see_the_room_gets_a_picture_for_the_model_only() -> None:
    async with home() as (look, _, _):
        made = await look.look({"room": "salon"}, asked(MATHIS))
    assert isinstance(made, Made) and made.files == ()
    [picture] = made.seen
    assert (picture.data, picture.media_type) == (JPEG, "image/jpeg")


@pytest.mark.parametrize("by", [Identified.VOICE, Identified.SAID, Identified.UNKNOWN])
async def test_only_an_account_vouches_for_who_looks(by: Identified) -> None:
    async with home() as (look, _, relay):
        with pytest.raises(ToolFailed, match="own account"):
            await look.look({"room": "salon"}, asked(MATHIS, by))
    assert relay.pictures == 0


async def test_a_member_looks_only_at_a_room_whose_camera_lists_them() -> None:
    async with home() as (look, pairing, relay):
        with pytest.raises(ToolFailed, match="may not see"):
            await look.look({"room": "salon"}, asked(LEA))
        assert relay.pictures == 0
        await pairing.set_access(CAMERA.device.id, MediaAccess(viewers=frozenset({LEA})))
        made = await look.look({"room": "salon"}, asked(LEA))
    assert isinstance(made, Made) and made.seen


def rooms(look: LookTools, context: ToolContext) -> list[str]:
    """The rooms `look` is offered for in `context`, none when it is not offered."""
    offered = look.tools_for(context)
    return offered[0].spec.parameters["properties"]["room"]["enum"] if offered else []  # ty: ignore[not-subscriptable]


async def test_the_tool_is_offered_only_where_it_can_work() -> None:
    async with home() as (look, pairing, _):
        assert rooms(look, asked(MATHIS)) == ["salon"]  # their account may see the room a camera films
        assert rooms(look, asked(LEA)) == []  # the camera does not list her
        assert rooms(look, asked(MATHIS, Identified.VOICE)) == []  # a voice does not tell what they may see
        assert rooms(look, asked(None, Identified.UNKNOWN, at=SALON)) == ["salon"]  # in the room a camera films
        assert rooms(look, asked(None, Identified.UNKNOWN, at=SALON, opened=False)) == []  # a turn Nestor opened
        assert rooms(look, asked(None, Identified.UNKNOWN, at=Address("satellites", "cuisine"))) == []
        not_a_room = asked(None, Identified.UNKNOWN, at=Address("telegram", "salon"))
        assert rooms(look, not_a_room) == []  # a chat that happens to be named like the room
        await pairing.set_access(CAMERA.device.id, MediaAccess(viewers=frozenset({LEA})))
        assert rooms(look, asked(LEA)) == ["salon"]
        assert look.tools() == ()
    async with home(camera=False) as (look, _, _):
        assert rooms(look, asked(MATHIS)) == []


async def test_whoever_speaks_to_a_satellite_that_films_gets_what_is_in_front_of_it() -> None:
    async with home() as (look, _, _):
        for room in ({}, {"room": "salon"}):
            made = await look.look(room, asked(None, Identified.UNKNOWN, at=SALON))
            assert isinstance(made, Made) and [p.data for p in made.seen] == [JPEG]


async def test_a_turn_nestor_opened_in_the_room_does_not_look_for_whoever_is_there() -> None:
    """An alert or a task's result carries words nobody said in the room: they do not open its camera."""
    async with home() as (look, _, relay):
        for room in ({}, {"room": "salon"}):
            with pytest.raises(ToolFailed):
                await look.look(room, asked(None, Identified.UNKNOWN, at=SALON, opened=False))
    assert relay.pictures == 0


async def test_the_camera_s_own_rules_hold_for_whoever_is_in_the_room() -> None:
    async with home() as (look, pairing, relay):
        await pairing.set_access(CAMERA.device.id, MediaAccess(camera=False))
        with pytest.raises(ToolFailed, match="do not film now"):
            await look.look({}, asked(None, Identified.UNKNOWN, at=SALON))
    assert relay.pictures == 0


async def test_another_room_than_the_one_spoken_in_needs_an_account() -> None:
    kitchen = Address("satellites", "cuisine")  # the camera films the living room, not here
    async with home() as (look, _, relay):
        with pytest.raises(ToolFailed, match="own account"):
            await look.look({"room": "salon"}, asked(MATHIS, Identified.VOICE, at=kitchen))
        with pytest.raises(ToolFailed, match="which room"):
            await look.look({}, asked(MATHIS))
    assert relay.pictures == 0
