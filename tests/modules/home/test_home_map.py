"""The home's map as the agent gets it: rooms, what the home shows in each and its satellites, in the household
layer, never a state; who is home, to whoever speaks as far as each person shares it; bounded; and its devices named
with `@`."""

from nestor.core import PersonId
from nestor.modules.channels import Address
from nestor.modules.conversation import Layer, MentionKind, Mentions, TurnContext
from nestor.modules.home import Device, Granularity, HomeContext, HomeMentions, Room
from nestor.modules.household import Account, Household, Location, Person
from nestor.modules.identity import Speaker
from nestor.testing.home import StaticHome, StaticPresence

MATHIS = Person(id=PersonId("mathis"), name="Mathis", accounts=(Account.parse("telegram:42"),))
MATHILDE = Person(id=PersonId("mathilde"), name="Mathilde")
HOUSEHOLD = Household([MATHIS, MATHILDE])
TV = Device(
    id="x.tv_lg_c6", name="TV LG C6", kinds=("media_player", "switch"), parts=("Écran TV LG C6",), aliases=("Télé",)
)
WASHER = Device(
    id="x.lave_linge", name="Lave Linge", kinds=("sensor", "switch"), parts=("Phase", "Time remaining"), sensitive=True
)
ROOMS = [
    Room("salon", "Salon", aliases=("Séjour",), floor="Rez-de-chaussée", devices=(TV,)),
    Room("cuisine", "Cuisine", floor="Rez-de-chaussée", devices=(WASHER,)),
    Room("chambre", "Chambre", floor="Étage"),
]


def turn(speaker: Speaker) -> TurnContext:
    person = HOUSEHOLD.person(speaker.person) if speaker.person else None
    return TurnContext(person=person, speaker=speaker, address=Address("telegram", "42"), said="allume la télé")


def home(presence: StaticPresence | None = None, *, connected: bool = True) -> StaticHome:
    shared = (Device(id="x.shopping_list", name="Shopping list", kinds=("todo",)),)
    return StaticHome(presence, rooms=ROOMS, devices=shared, connected=connected)


async def test_the_map_names_each_room_what_is_in_it_and_nestors_satellites_without_a_state() -> None:
    presence = StaticPresence(Granularity.PERSON_ROOM).set("mathis", home=True, room="salon")
    presence.set("mathilde", home=False)
    context = HomeContext(home(presence), HOUSEHOLD, lambda: [("salon", "Reachy"), ("grenier", "Old speaker")])

    sections = await context.context(turn(Speaker.account(MATHIS.id)))

    assert sections[Layer.HOUSEHOLD].splitlines()[1:] == [
        "Rez-de-chaussée:",
        "- Salon (also Séjour): TV LG C6 (media_player, switch, also Télé): Écran TV LG C6; "
        "the household's satellite Reachy",
        "- Cuisine: Lave Linge (sensor, switch, sensitive): Phase, Time remaining",
        "Étage:",
        "- Chambre: nothing shown",
        "- No room: Shopping list (todo)",
    ], "a satellite in a room the home does not know is left out"
    assert list(sections) == [Layer.HOUSEHOLD], "who is home belongs to the turn's situation"
    told = context.told(MATHIS.id)
    assert told is not None and told.splitlines()[1:] == ["- Mathis: home, in Salon", "- Mathilde: away"]
    assert "never look a person or their phone up" in told


async def test_who_is_home_is_told_to_anyone_coarsely_to_someone_nobody_knows_and_nothing_once_the_home_is_gone() -> (
    None
):
    presence = StaticPresence(Granularity.PERSON_ROOM).set("mathis", home=True, room="salon")
    presence.set("mathilde", home=False, place="Aix")
    sharing = Household([MATHIS, Person(id=PersonId("mathilde"), name="Mathilde", location=Location.PLACE)])
    context = HomeContext(home(presence), sharing)
    gone = HomeContext(home(presence, connected=False), sharing)

    stranger = context.told(None)
    assert stranger is not None and stranger.splitlines()[1:] == ["- Mathis: home", "- Mathilde: away"]
    rooms = StaticPresence(Granularity.OCCUPIED_ROOMS).set("mathis", home=True)
    rooms.occupied.add("chambre")
    by_rooms = HomeContext(home(rooms), sharing)
    assert "- Mathis: home" in (by_rooms.told(None) or "")
    assert "Occupied rooms" not in (by_rooms.told(None) or ""), "no room to someone nobody knows"
    assert "Occupied rooms: Chambre" in (by_rooms.told(MATHIS.id) or "")
    assert gone.told(MATHIS.id) is None
    assert await gone.context(turn(Speaker.account(MATHIS.id))) == {}


async def test_where_someone_out_is_says_their_place_only_to_themselves_or_when_they_share_it() -> None:
    presence = StaticPresence().set("mathis", home=False, place="Bureau").set("mathilde", home=False, place="Aix")
    sharing = Household([MATHIS, Person(id=PersonId("mathilde"), name="Mathilde", location=Location.PLACE)])

    def told(household: Household) -> list[str]:
        said = HomeContext(home(presence), household).told(MATHIS.id)
        return said.splitlines()[1:] if said else []

    assert told(HOUSEHOLD) == ["- Mathis: away, at Bureau", "- Mathilde: away"], "his own place, not hers"
    assert told(sharing) == ["- Mathis: away, at Bureau", "- Mathilde: away, at Aix"]


async def test_a_map_too_long_drops_the_parts_then_says_what_it_left_out() -> None:
    async def shown(limit: int) -> str:
        sections = await HomeContext(home(), HOUSEHOLD, limit=limit).context(turn(Speaker.unknown()))
        return sections[Layer.HOUSEHOLD]

    full = await shown(10_000)
    brief = await shown(len(full) - 1)
    cut = await shown(len(brief) - 1)

    assert "Phase" in full and "Phase" not in brief and "Lave Linge (sensor, switch, sensitive)" in brief
    assert len(cut) <= len(brief) and cut.endswith("the home's tools list them)") and "Shopping list" not in cut


def test_devices_are_named_with_at_like_rooms() -> None:
    mentions = Mentions([HomeMentions(home())])

    named = mentions.named("@tv-lg-c6 dans le @salon, et @shopping-list", MATHIS)

    assert [(m.kind, m.label) for m in named] == [
        (MentionKind.DEVICE, "TV LG C6"),
        (MentionKind.ROOM, "Salon"),
        (MentionKind.DEVICE, "Shopping list"),
    ]
    assert "in Salon" in HomeMentions(home()).instruction(named[0])
