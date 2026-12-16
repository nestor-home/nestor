"""Where subscriptions are kept, and the push services notifications go through (Web Push, RFC 8030)."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import datetime

from nestor.core import Component
from nestor.modules.push.types import Pushed, PushMessage, PushSubscription


class PushSubscriptions(Component, ABC):
    """The devices each account turned notifications on for. Contract (checked by
    `nestor.testing.push.PushSubscriptionsContract`): `add` keeps one subscription per endpoint, the latest (a browser
    that subscribes again, or another account signed in on it, replaces it), and returns it; `of` lists an account's,
    oldest first; `remove` forgets one and says whether it was there; `succeeded` records when their push services last
    took a notification, for several at once (those a message reached), ignoring those already forgotten."""

    @abstractmethod
    async def add(self, subscription: PushSubscription) -> PushSubscription: ...

    @abstractmethod
    async def of(self, account_id: str) -> Sequence[PushSubscription]: ...

    @abstractmethod
    async def remove(self, subscription_id: str) -> bool: ...

    @abstractmethod
    async def succeeded(self, subscription_ids: Sequence[str], at: datetime) -> None: ...


class PushService(Component, ABC):
    """Sends notifications to the devices' push services (Web Push: RFC 8030, encrypted for the device by RFC 8291,
    signed with Nestor's key by RFC 8292), so that the push service reads nothing of them.

    `application_server_key` is the public half of that key, base64url, as a browser takes it to subscribe; the private
    half never leaves the adapter and the vault.

    Contract (checked by `nestor.testing.push.PushServiceContract`): `send` returns `SENT` when the push service took
    it, `GONE` when it says the device takes none any more (404, 410); anything else it answers (429, 5xx) and a
    network failure raise `ProviderError`, transient but for a refusal that will not change (another 4xx)."""

    @property
    @abstractmethod
    def application_server_key(self) -> str: ...

    @abstractmethod
    async def send(self, subscription: PushSubscription, message: PushMessage) -> Pushed: ...
