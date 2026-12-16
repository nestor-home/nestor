"""Doubles and contract suites for notifications: subscriptions kept in memory, a push service that records what it
sends and answers as told."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

from nestor.core import ProviderError
from nestor.modules.push import Pushed, PushMessage, PushService, PushSubscription, PushSubscriptions

TAKEN = 201  # what a push service answers when it takes a notification
GONE = (404, 410)
MESSAGE = PushMessage(title="Richie", body="Ton colis est arrivé, il est chez la voisine.", url="/chat", tag="t1")


def subscription(
    account_id: str = "a1", endpoint: str = "https://push.example/send/1", **fields: str
) -> PushSubscription:
    """A browser's subscription, its keys well formed (RFC 8291's example user agent)."""
    return PushSubscription(
        id=fields.get("id", endpoint.rsplit("/", 1)[-1]),
        account_id=account_id,
        endpoint=endpoint,
        p256dh=fields.get(
            "p256dh", "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        ),
        auth=fields.get("auth", "BTBZMqHH6r4Tts7J_aSIgg"),
        label=fields.get("label", "Firefox on Linux"),
        created_at=datetime(2026, 12, 1, 9, tzinfo=UTC),
    )


class InMemoryPushSubscriptions(PushSubscriptions):
    name = "push-subscriptions"

    def __init__(self) -> None:
        self.kept: dict[str, PushSubscription] = {}

    async def add(self, subscription: PushSubscription) -> PushSubscription:
        for known in [k for k, s in self.kept.items() if s.endpoint == subscription.endpoint]:
            del self.kept[known]
        self.kept[subscription.id] = subscription
        return subscription

    async def of(self, account_id: str) -> Sequence[PushSubscription]:
        return sorted((s for s in self.kept.values() if s.account_id == account_id), key=lambda s: s.created_at)

    async def remove(self, subscription_id: str) -> bool:
        return self.kept.pop(subscription_id, None) is not None

    async def succeeded(self, subscription_ids: Sequence[str], at: datetime) -> None:
        for subscription_id in subscription_ids:
            if (found := self.kept.get(subscription_id)) is not None:
                self.kept[subscription_id] = replace(found, last_success_at=at)


class RecordingPushService(PushService):
    """Takes every notification (`sent`), unless a device's push service is told to answer otherwise: `answers`, by
    endpoint, the HTTP status it answers."""

    name = "recording-push"

    def __init__(self) -> None:
        self.answers: dict[str, int] = {}
        self.sent: list[tuple[str, PushMessage]] = []  # (subscription id, what it showed)

    @property
    def application_server_key(self) -> str:
        return "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"

    async def send(self, subscription: PushSubscription, message: PushMessage) -> Pushed:
        status = self.answers.get(subscription.endpoint, TAKEN)
        if status in GONE:
            return Pushed.GONE
        if not 200 <= status < 300:
            raise ProviderError(self.name, f"HTTP {status}", transient=status == 429 or status >= 500)
        self.sent.append((subscription.id, message))
        return Pushed.SENT


class PushSubscriptionsContract:
    """Behaviour every `PushSubscriptions` must show. Implement `subscriptions()`; it is used as a context manager."""

    def subscriptions(self) -> PushSubscriptions:
        raise NotImplementedError

    async def test_each_account_lists_its_own_devices_oldest_first(self) -> None:
        phone = subscription("a1", "https://push.example/send/phone")
        laptop = replace(
            subscription("a1", "https://push.example/send/laptop"), created_at=datetime(2026, 12, 2, tzinfo=UTC)
        )
        other = subscription("a2", "https://push.example/send/other")
        async with self.subscriptions() as kept:
            for s in (laptop, other, phone):
                assert await kept.add(s) == s
            assert [s.id for s in await kept.of("a1")] == ["phone", "laptop"]
            assert await kept.of("a2") == [other]
            assert await kept.of("nobody") == []

    async def test_a_device_subscribed_again_is_kept_once_as_its_latest(self) -> None:
        first = subscription("a1", "https://push.example/send/same", id="first")
        again = replace(subscription("a2", "https://push.example/send/same", id="again"), auth="AAAAAAAAAAAAAAAAAAAAAA")
        async with self.subscriptions() as kept:
            await kept.add(first)
            await kept.add(again)
            assert await kept.of("a1") == [], "another account signed in on the browser: it rings for them now"
            assert await kept.of("a2") == [again]

    async def test_a_device_removed_is_gone_and_success_is_kept(self) -> None:
        at = datetime(2026, 12, 15, 18, 30, tzinfo=UTC)
        async with self.subscriptions() as kept:
            for name in ("phone", "laptop", "tablet"):
                await kept.add(subscription("a1", f"https://push.example/send/{name}"))
            await kept.succeeded(["phone", "laptop", "forgotten"], at)
            assert {s.id: s.last_success_at for s in await kept.of("a1")} == {
                "phone": at,
                "laptop": at,
                "tablet": None,
            }
            await kept.remove("laptop")
            await kept.remove("tablet")
            assert await kept.remove("phone") is True
            assert await kept.remove("phone") is False, "already gone"
            assert await kept.of("a1") == []


class PushServiceContract:
    """Behaviour every `PushService` must show. Implement `service()` (used as a context manager), `subscribed(answer)`:
    a device whose push service answers the HTTP status `answer`, and `shown(device)`: what that device decrypted of
    the last notification its push service took, `None` before any."""

    def service(self) -> PushService:
        raise NotImplementedError

    async def subscribed(self, answer: int) -> PushSubscription:
        raise NotImplementedError

    def shown(self, device: PushSubscription) -> PushMessage | None:
        raise NotImplementedError

    async def test_what_the_push_service_takes_is_what_the_device_shows(self) -> None:
        async with self.service() as service:
            assert service.application_server_key, "browsers subscribe with it"
            device = await self.subscribed(TAKEN)
            assert self.shown(device) is None
            assert await service.send(device, MESSAGE) is Pushed.SENT
            assert self.shown(device) == MESSAGE

    async def test_a_device_that_takes_none_any_more_is_gone(self) -> None:
        async with self.service() as service:
            for status in GONE:
                assert await service.send(await self.subscribed(status), MESSAGE) is Pushed.GONE, status

    async def test_a_push_service_that_does_not_take_it_raises_a_provider_error(self) -> None:
        async with self.service() as service:
            for status, transient in ((429, True), (503, True), (400, False), (413, False)):
                device = await self.subscribed(status)
                try:
                    await service.send(device, MESSAGE)
                except ProviderError as error:
                    assert error.transient is transient, status
                else:
                    raise AssertionError(f"HTTP {status} was taken for sent")
                assert self.shown(device) is None, status
