"""The doubles of notifications keep their contracts, and the contracts reject a double that breaks them."""

import pytest

from nestor.modules.push import Pushed, PushMessage, PushService, PushSubscription, PushSubscriptions
from nestor.testing.push import (
    InMemoryPushSubscriptions,
    PushServiceContract,
    PushSubscriptionsContract,
    RecordingPushService,
    subscription,
)


class TestInMemoryPushSubscriptions(PushSubscriptionsContract):
    def subscriptions(self) -> PushSubscriptions:
        return InMemoryPushSubscriptions()


class TestRecordingPushService(PushServiceContract):
    @pytest.fixture(autouse=True)
    def _service(self) -> None:
        self.push = RecordingPushService()

    def service(self) -> PushService:
        return self.push

    async def subscribed(self, answer: int) -> PushSubscription:
        device = subscription(endpoint=f"https://push.example/send/{answer}-{len(self.push.answers)}")
        self.push.answers[device.endpoint] = answer
        return device

    def shown(self, device: PushSubscription) -> PushMessage | None:
        return next((m for i, m in reversed(self.push.sent) if i == device.id), None)


async def test_the_contract_rejects_a_store_that_keeps_a_device_twice() -> None:
    class Twice(InMemoryPushSubscriptions):
        async def add(self, subscription: PushSubscription) -> PushSubscription:
            self.kept[subscription.id] = subscription
            return subscription

    class Broken(PushSubscriptionsContract):
        def subscriptions(self) -> PushSubscriptions:
            return Twice()

    with pytest.raises(AssertionError):
        await Broken().test_a_device_subscribed_again_is_kept_once_as_its_latest()


async def test_the_contract_rejects_a_service_that_takes_an_expired_device_for_sent() -> None:
    class Blind(RecordingPushService):
        async def send(self, subscription: PushSubscription, message: PushMessage) -> Pushed:
            return Pushed.SENT

    class Broken(TestRecordingPushService):
        def service(self) -> PushService:
            return self.push

    broken = Broken()
    broken.push = Blind()
    with pytest.raises(AssertionError):
        await broken.test_a_device_that_takes_none_any_more_is_gone()
