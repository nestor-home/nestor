"""Notifications from the admin: a person turns them on for the browser they use, sees their own devices and turns one
off; nobody sees or turns off another's. Only an https push service is taken, and without the web nothing can ring.
Nothing rings while their page says the thread is in front of them; once it stops saying so, it rings again."""

import asyncio
from pathlib import Path

import pytest

import nestor.modules.push.service
from nestor.modules.accounts import Role
from nestor.modules.conversation import AssistantTurn
from nestor.modules.push import PushSent, PushSubscribed, PushUnavailable, PushUnsubscribed
from nestor.testing.push import subscription

from ....harness import Api, Harness

PHONE = subscription(endpoint="https://fcm.googleapis.com/fcm/send/phone")


def device(endpoint: str = PHONE.endpoint, label: str = "Chrome sur Android") -> dict[str, object]:
    """What the page sends: the browser's `PushSubscription.toJSON()` and a name for the device."""
    return {"endpoint": endpoint, "keys": {"p256dh": PHONE.p256dh, "auth": PHONE.auth}, "label": label}


async def test_a_person_turns_notifications_on_for_a_device_sees_it_and_turns_it_off(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True) as admin:
        api = await admin.api()
        push = (await api.get("/api/v1/push")).json()
        added = await api.post("/api/v1/push/devices", device())
        again = await api.post("/api/v1/push/devices", device(label="Chrome"))  # the browser subscribed again
        listed = (await api.get("/api/v1/push/devices")).json()
        removed = await api.delete(f"/api/v1/push/devices/{listed[0]['id']}")
        after = (await api.get("/api/v1/push/devices")).json()
        journaled = await admin.nestor.journal.history(PushSubscribed, PushUnsubscribed)

    assert push["unavailable"] is None and push["public_key"] == admin.nestor.push.public_key
    assert len(push["public_key"]) == 87, "an uncompressed P-256 point, base64url: what the browser subscribes with"
    assert added.status_code == again.status_code == 201
    assert [(d["label"], d["endpoint"]) for d in listed] == [("Chrome", PHONE.endpoint)], "one device, its latest"
    assert removed.status_code == 204 and after == []
    assert [type(e) for e in journaled] == [PushSubscribed, PushSubscribed, PushUnsubscribed]


async def test_nobody_sees_or_turns_off_anothers_devices(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        mine, hers = await admin.api(), await admin.api("mathilde")
        added = (await mine.post("/api/v1/push/devices", device())).json()
        seen = (await hers.get("/api/v1/push/devices")).json()
        removed = await hers.delete(f"/api/v1/push/devices/{added['id']}")
        kept = (await mine.get("/api/v1/push/devices")).json()

    assert seen == []
    assert removed.status_code == 404 and removed.json()["error"]["code"] == "push_device_unknown"
    assert [d["id"] for d in kept] == [added["id"]]


async def test_only_an_https_push_service_with_a_browsers_keys_is_taken(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True) as admin:
        api = await admin.api()
        plain = await api.post("/api/v1/push/devices", device("http://push.example/send/1"))
        local = await api.post("/api/v1/push/devices", device("file:///etc/passwd"))
        broken = await api.post("/api/v1/push/devices", {**device(), "keys": {"p256dh": "AAAA", "auth": PHONE.auth}})
        listed = (await api.get("/api/v1/push/devices")).json()

    assert [r.status_code for r in (plain, local, broken)] == [400] * 3
    assert {r.json()["error"]["code"] for r in (plain, local, broken)} == {"push_subscription_invalid"}
    assert listed == []


async def test_without_the_web_notifications_cannot_be_turned_on(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        api = await admin.api()
        push = (await api.get("/api/v1/push")).json()
        added = await api.post("/api/v1/push/devices", device())

    assert push == {"public_key": None, "unavailable": PushUnavailable.NO_WEB}
    assert added.status_code == 409 and added.json()["error"]["code"] == "push_unavailable"


# a push service on the household's network: refused before anything is sent, but every notification is journaled
UNREACHABLE = "https://127.0.0.1/push/laptop"


async def answered(admin: Harness, api: Api, viewing: bool) -> list[PushSent]:
    """Mathis writes on his thread, his page saying it is in front of him or not; the notifications his answer rang."""
    await api.post("/api/v1/push/devices", device(UNREACHABLE))
    if viewing:
        assert (await api.post("/api/v1/chat/viewing")).status_code == 204
    assert (await api.post("/api/v1/chat/messages", {"text": "Allume le salon"})).status_code == 200
    async with asyncio.timeout(5):
        while not await admin.nestor.journal.history(AssistantTurn):
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # what the answer rings, if anything
    return await admin.nestor.journal.history(PushSent)


async def test_nothing_rings_while_the_thread_is_in_front_of_the_person(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("C'est allumé.",)) as admin:
        assert await answered(admin, await admin.api(), viewing=True) == []


async def test_it_rings_once_the_page_stopped_saying_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nestor.modules.push.service, "VIEWING_S", 0.0)  # its word is already stale
    async with Harness(tmp_path, chat=True, replies=("C'est allumé.",)) as admin:
        [sent] = await answered(admin, await admin.api(), viewing=True)
    assert (sent.person, sent.reached, len(sent.failed)) == ("mathis", (), 1), "tried: its push service is refused"
