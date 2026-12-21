"""Notifications from the admin: a person turns them on for the browser they use, sees their own devices and turns one
off; nobody sees or turns off another's. Only an https push service is taken, and without the web nothing can ring.
Nothing rings while one of their open pages has the thread in front of them; once it is hidden or closed, it rings."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from nestor.modules.accounts import Role
from nestor.modules.channels import chat
from nestor.modules.conversation import AssistantTurn
from nestor.modules.push import PushSent, PushSubscribed, PushUnavailable, PushUnsubscribed
from nestor.testing.push import subscription

from ....harness import Api, EventStream, Harness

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


async def answered(
    admin: Harness, api: Api, *, viewing: bool, hidden: bool = False, then: Callable[[], None] = lambda: None
) -> list[PushSent]:
    """Mathis writes on his thread from a page that has it in front of him or not (shown, then hidden), `then`
    happening before he writes; the notifications his answer rang."""
    await api.post("/api/v1/push/devices", device(UNREACHABLE))
    async with EventStream(api) as page:
        _, hello = await page.next("hello")
        if viewing:
            put = await api.put(f"/api/v1/live/{hello['stream']}/viewing", {"viewing": True})
            assert put.status_code == 204
        if hidden:
            await api.put(f"/api/v1/live/{hello['stream']}/viewing", {"viewing": False})
        then()
        sent = await api.post("/api/v1/chat/messages", {"id": uuid4().hex, "text": "Allume le salon"})
        assert sent.status_code == 202
        async with asyncio.timeout(5):
            while not await admin.nestor.journal.history(AssistantTurn):
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)  # what the answer rings, if anything
    return await admin.nestor.journal.history(PushSent)


async def test_nothing_rings_while_the_thread_is_in_front_of_the_person(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("C'est allumé.",)) as admin:
        assert await answered(admin, await admin.api(), viewing=True) == []


async def test_it_rings_once_the_page_is_hidden(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("C'est allumé.",)) as admin:
        [sent] = await answered(admin, await admin.api(), viewing=True, hidden=True)
    assert (sent.person, sent.reached, len(sent.failed)) == ("mathis", (), 1), "tried: its push service is refused"


async def test_it_rings_once_the_page_stopped_saying_the_thread_is_in_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page frozen in the background (a phone asleep) cannot say it stopped, and its stream may look open."""
    async with Harness(tmp_path, chat=True, replies=("C'est allumé.",)) as admin:
        later = chat.monotonic() + chat.VIEWING_S + 1

        def asleep() -> None:
            monkeypatch.setattr(chat, "monotonic", lambda: later)

        [sent] = await answered(admin, await admin.api(), viewing=True, then=asleep)
    assert sent.person == "mathis"


async def test_it_rings_once_the_page_that_showed_it_is_closed(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("C'est allumé.",)) as admin:
        api = await admin.api()
        await api.post("/api/v1/push/devices", device(UNREACHABLE))
        async with EventStream(api) as page:
            _, hello = await page.next("hello")
            await api.put(f"/api/v1/live/{hello['stream']}/viewing", {"viewing": True})
        async with asyncio.timeout(5):  # the server sees it closed once it next writes to it
            while (await api.put(f"/api/v1/live/{hello['stream']}/viewing", {"viewing": False})).status_code != 404:
                await asyncio.sleep(0.05)
        await api.post("/api/v1/chat/messages", {"id": uuid4().hex, "text": "Allume le salon"})
        async with asyncio.timeout(5):
            while not await admin.nestor.journal.history(PushSent):
                await asyncio.sleep(0.01)


async def test_a_page_says_only_for_its_own_account_whether_the_thread_is_in_front(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        async with EventStream(await admin.api()) as page:
            _, hello = await page.next("hello")
            hers = await (await admin.api("mathilde")).put(f"/api/v1/live/{hello['stream']}/viewing", {"viewing": True})
        closed = await (await admin.api()).put(f"/api/v1/live/{hello['stream']}/viewing", {"viewing": True})
    assert (hers.status_code, hers.json()["error"]["code"]) == (404, "live_stream_unknown")
    assert closed.status_code == 404, "a page closed with its stream"
