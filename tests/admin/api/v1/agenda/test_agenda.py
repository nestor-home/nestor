"""What waits on the household, as the admin shows it: messages on their way, and sensitive actions waiting for their
person, each visible to whom it concerns."""

from pathlib import Path

from nestor.core import PersonId
from nestor.modules.accounts import Role
from nestor.modules.channels import Address
from nestor.modules.cognition.model import ToolCall
from nestor.modules.cognition.tools import ToolContext
from nestor.modules.identity import Identified, Speaker

from ....harness import Harness

SALON = Address("speaker", "salon")
MATHIS, MATHILDE = PersonId("mathis"), PersonId("mathilde")


async def test_messages_on_their_way_show_to_whom_they_concern(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        book = admin.nestor.message_book
        await admin.nestor.messenger.close()  # nothing delivers it: it stays on its way
        message = await book.request(MATHILDE, "Tu rentres à quelle heure ?", requested_by=MATHIS)
        for login in ("mathilde", "lucie"):
            await admin.account(login, Role.MEMBER, login)
        seen = {
            login: [m["id"] for m in (await (await admin.api(login)).get("/api/v1/messages")).json()["pending"]]
            for login in ("mathis", "mathilde", "lucie")
        }
        (waiting,) = (await (await admin.api()).get("/api/v1/messages")).json()["pending"]

    assert seen == {"mathis": [message.message_id], "mathilde": [message.message_id], "lucie": []}
    assert (waiting["to"]["id"], waiting["requested_by"]["id"]) == ("mathilde", "mathis")


async def test_a_sensitive_action_waits_for_its_person_who_alone_answers_it_here(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        confirmations = admin.nestor.confirmations
        await confirmations.confirm(
            ToolCall("c1", "unlock", {"door": "entrée"}),
            ToolContext(address=SALON, speaker=Speaker(MATHIS, Identified.SAID)),
            about="Unlocks a door.",
        )
        await admin.account("mathilde", Role.ADMIN, "mathilde")
        owner, other = await admin.api(), await admin.api("mathilde")
        (waiting,) = (await owner.get("/api/v1/confirmations")).json()
        assert (waiting["person"]["id"], waiting["tool"], waiting["arguments"], waiting["yours"]) == (
            "mathis",
            "unlock",
            {"door": "entrée"},
            True,
        )
        assert (await other.get("/api/v1/confirmations")).json()[0]["yours"] is False, "an admin sees it, not theirs"
        path = f"/api/v1/confirmations/{waiting['id']}/answer"
        assert (await other.post(path, {"approved": True})).json()["error"]["code"] == "confirmation_unknown"
        assert admin.unlocked == []

        answered = (await owner.post(path, {"approved": True})).json()
        assert answered == {"approved": True, "result": "unlocked"}
        assert admin.unlocked == [{"door": "entrée"}]
        assert (await owner.get("/api/v1/confirmations")).json() == []
        assert (await owner.post(path, {"approved": True})).json()["error"]["code"] == "confirmation_unknown"
