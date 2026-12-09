"""The agent as the household sees it: what it is doing now, live on the journal's stream, its quiet
hours and the follow-ups it has scheduled, readable without the configuration's rights."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from nestor.core import Event, PersonId, utc_now
from nestor.modules.accounts import Role
from nestor.modules.conversation import About, Notification, Source
from nestor.modules.initiative import DoNotDisturbEnded
from nestor.modules.memory import MemoryRecorded
from nestor.modules.satellites import SatelliteSlept, SatelliteWoke, Sleep, Wake

from ....harness import EventStream, Harness


def around_now(hours: int) -> str:
    """Quiet hours from `hours` before now to `hours` after, in the harness's time zone."""
    local = utc_now().astimezone(ZoneInfo("Europe/Paris"))
    return "-".join((local + timedelta(hours=h)).strftime("%H:%M") for h in (-hours, hours))


def heard(awake: bool) -> Event:
    """A satellite of the living room wakes, or sleeps again."""
    if awake:
        return SatelliteWoke(source="satellite", device_id="reachy-1", room="salon", by=Wake.WORD, word="hey", score=1)
    return SatelliteSlept(source="satellite", device_id="reachy-1", room="salon", reason=Sleep.ANSWERED, turn=True)


async def test_a_member_reads_what_the_agent_is_doing(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        member = await admin.api("mathilde")
        activity = await member.get("/api/v1/agent/activity")
        assert activity.status_code == 200, activity.text
        body = activity.json()
        assert {k: v for k, v in body.items() if k != "since"} == {
            "state": "idle",
            "replies": 0,
            "tasks": 0,
            "listening_rooms": [],
            "quiet": False,
        }
        await admin.nestor.journal.publish(heard(True))
        await asyncio.sleep(0.01)
        listening = (await member.get("/api/v1/agent/activity")).json()
        assert listening["state"] == "listening" and listening["listening_rooms"] == ["salon"]


async def test_the_journal_stream_says_what_the_agent_does_as_it_changes(tmp_path: Path) -> None:
    async with Harness(tmp_path, quiet_hours=around_now(1)) as admin, EventStream(await admin.api()) as stream:
        first = await stream.activity()
        assert first["state"] == "sleeping" and first["quiet"]
        await admin.nestor.journal.publish(heard(True))
        assert (await stream.activity())["state"] == "listening"
        await admin.nestor.journal.publish(heard(False))
        back = await stream.activity()
        assert back["state"] == "sleeping"
        _, item = await stream.event()
        assert item["type"] in ("satellite.woke", "satellite.slept"), "entries still come, with their position"


async def test_an_account_without_the_agents_scope_gets_entries_but_no_activity(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.account("lucie", Role.GUEST, "lucie")
        guest = await admin.api("lucie")
        assert (await guest.get("/api/v1/agent/activity")).status_code == 403
        async with EventStream(guest) as stream:
            assert await stream.frame() == "retry: 3000"
            await admin.nestor.journal.publish(heard(True))
            await admin.nestor.journal.publish(
                MemoryRecorded(source="memory", memory_id="m1", text="Lucie aime le thé", place="people/lucie")
            )
            frame = dict(line.split(": ", 1) for line in (await stream.frame()).splitlines())
            assert frame["event"] == "item" and json.loads(frame["data"])["detail"] == "Lucie aime le thé"


async def test_the_quiet_hours_and_scheduled_follow_ups_are_readable_each_to_whom_they_concern(
    tmp_path: Path,
) -> None:
    start, end = around_now(-2).split("-")  # from in two hours to two hours ago: not now, so it may speak
    async with Harness(
        tmp_path, quiet_hours=f"{start}-{end}", speaker=True, replies=("Ton colis est arrivé.",)
    ) as admin:
        mathis = admin.nestor.household.person(PersonId("mathis"))
        before = utc_now()
        spoken = await admin.nestor.courier.deliver(
            mathis, Notification("Le colis est arrivé.", About(Source.ALERT, "a1")), unprompted=True
        )
        assert spoken is not None and str(spoken.address) == "voice:salon"
        initiative = (await (await admin.api()).get("/api/v1/agent/initiative")).json()
        assert initiative["quiet_hours"] == {"start": start, "end": end, "timezone": "Europe/Paris", "active": False}
        (follow_up,) = initiative["upcoming"]
        assert {k: v for k, v in follow_up.items() if k != "due_at"} == {
            "delivery": "alert:a1",
            "person": {"id": "mathis", "name": "Mathis"},
            "spoken_on": "voice:salon",
            "written_on": "memory:main",
        }
        due = admin.nestor.courier.scheduled()[0].due_at
        assert due - before >= timedelta(seconds=180) and follow_up["due_at"].startswith(due.strftime("%Y-%m-%dT%H:%M"))

        await admin.account("mathilde", Role.MEMBER, "mathilde")
        mathilde = await admin.api("mathilde")
        theirs = (await mathilde.get("/api/v1/agent/initiative")).json()
        assert theirs["quiet_hours"]["start"] == start and theirs["upcoming"] == [], "only what concerns them"


async def test_without_quiet_hours_the_agent_may_speak_at_any_hour(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        assert (await (await admin.api()).get("/api/v1/agent/initiative")).json() == {
            "quiet_hours": None,
            "do_not_disturb": [],
            "upcoming": [],
        }


async def test_a_do_not_disturb_is_lifted_here_by_whoever_asked_for_it_or_an_admin(tmp_path: Path) -> None:
    """Anyone may still lift it aloud, through the agent; from the admin, only its author and whoever manages every
    alert."""
    async with Harness(tmp_path) as admin:
        book, until = admin.nestor.do_not_disturb, utc_now() + timedelta(hours=3)
        theirs = await book.begin({"salon"}, until, by=PersonId("mathilde"))
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        await admin.account("lucie", Role.MEMBER, "lucie")
        owner, mathilde, lucie = await admin.api(), await admin.api("mathilde"), await admin.api("lucie")
        lift = f"/api/v1/agent/do-not-disturb/{theirs.id}/end"

        [seen] = (await lucie.get("/api/v1/agent/initiative")).json()["do_not_disturb"]
        assert (seen["id"], seen["rooms"], seen["by"]["id"], seen["liftable"]) == (
            theirs.id,
            ["salon"],
            "mathilde",
            False,
        )
        refused = await lucie.post(lift)
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "forbidden"
        assert book.silenced("salon")

        [own] = (await mathilde.get("/api/v1/agent/initiative")).json()["do_not_disturb"]
        assert own["liftable"] is True
        assert (await mathilde.post(lift)).status_code == 204
        assert not book.silenced("salon")
        [ended] = await admin.nestor.journal.history(DoNotDisturbEnded)
        assert ended.by == PersonId("mathilde")
        again = await mathilde.post(lift)
        assert again.status_code == 404 and again.json()["error"]["code"] == "do_not_disturb_unknown"

        hers = await book.begin({"salon"}, until, by=PersonId("mathilde"))
        assert (await owner.post(f"/api/v1/agent/do-not-disturb/{hers.id}/end")).status_code == 204
