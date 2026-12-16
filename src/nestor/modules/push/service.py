"""Notifications on people's devices for what Nestor writes on their thread on the web.

The web is the written channel of whoever has no `reach` (`Reach`): a message Nestor writes there, an answer or one it
brings by itself, rings every device its person turned notifications on for. A message that went to their `reach`
rang there and is not on the thread; their own messages never ring. Nothing rings while the person is looking at their
thread: the page says so while it is in front of them (`viewing`), and a device always shows what it receives, as
browsers expect of a push. Quiet hours change nothing: the device decides how it rings.

What shows is the message, shortened; of a private one (a mail), only its subject (`AssistantTurn.private`). It
travels encrypted for the device: its push service reads nothing of it. Each message rings on its own, a few at a time,
so that a push service slow to answer delays only its own devices.
"""

import asyncio
import binascii
import contextlib
import logging
import time
import urllib.parse
from collections.abc import Callable, Sequence

from nestor.core import Component, ContractError, PersonId, ProviderError, b64url_decode, new_id, shorten, utc_now
from nestor.core.i18n import Locale, Localizer, Message
from nestor.modules.accounts import Account, AccountDisabled
from nestor.modules.channels import ChatChannel
from nestor.modules.conversation import AssistantTurn
from nestor.modules.journal import Journal, Subscription
from nestor.modules.push.events import PushExpired, PushSent, PushSubscribed, PushUnsubscribed
from nestor.modules.push.ports import PushService, PushSubscriptions
from nestor.modules.push.types import Pushed, PushMessage, PushSubscription, PushUnavailable

log = logging.getLogger(__name__)

THREAD = "/chat"  # the admin's page of a person's thread: where a notification opens
BODY_CHARS = 240  # what a notification shows of a message; a phone shows less
ENDPOINT_CHARS = 2048  # what a subscription's address may hold
LABEL_CHARS = 80  # what the name of a device may hold
P256DH_BYTES = 65  # an uncompressed P-256 point
AUTH_BYTES = 16
VIEWING_S = 45.0  # how long the page's word that the thread is in front of the person holds; it says it every 20 s
RINGING = 4  # messages ringing at once


class InvalidSubscription(ContractError):
    """What a browser gave to subscribe is not a Web Push subscription Nestor can send to."""


class WebPush(Component):
    """Subscriptions of each account's devices, and the notifications Nestor's messages on a thread ring there.

    `web`: the web channel (`None` without one); `service`: the push services' sender (`None` without the
    vault that keeps its key); `account_of`: a person's active account; `locale`: the household's, for an account that
    chose none; `title`: who writes, Nestor's name in the household."""

    name = "web-push"

    def __init__(
        self,
        journal: Journal,
        subscriptions: PushSubscriptions,
        service: PushService | None,
        *,
        web: ChatChannel | None,
        account_of: Callable[[PersonId], Account | None],
        localizer: Localizer,
        locale: Locale,
        title: str,
    ) -> None:
        self.journal, self.subscriptions, self.service = journal, subscriptions, service
        self.web, self.account_of = web, account_of
        self.localizer, self.locale, self.title = localizer, locale, title
        self._subscription: Subscription | None = None
        self._worker: asyncio.Task[None] | None = None
        self._ringing = asyncio.Semaphore(RINGING)
        self._rings: set[asyncio.Task[None]] = set()
        # by account: until when their page said the thread is in front of them; in memory only, reading is no effect
        self._viewing: dict[str, float] = {}

    @property
    def unavailable(self) -> PushUnavailable | None:
        """Why notifications cannot be turned on; `None` when they can."""
        if self.web is None:
            return PushUnavailable.NO_WEB
        return PushUnavailable.NO_SECRET_KEY if self.service is None else None

    @property
    def public_key(self) -> str | None:
        """What a browser subscribes with (`applicationServerKey`), when notifications can be turned on."""
        return self.service.application_server_key if self.unavailable is None and self.service is not None else None

    async def start(self) -> None:
        if self.unavailable is None:
            self._subscription = subscription = self.journal.subscribe(AssistantTurn, AccountDisabled)
            self._worker = asyncio.create_task(self._listen(subscription), name="web push")

    async def close(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None
        rings, self._rings = self._rings, set()
        for ring in rings:
            ring.cancel()
        await asyncio.gather(*rings, return_exceptions=True)

    async def subscribe(
        self, account_id: str, *, endpoint: str, p256dh: str, auth: str, label: str = ""
    ) -> PushSubscription:
        """Turn notifications on for the device of `account_id` that gave this subscription; `InvalidSubscription`
        for one that is not https or whose keys are not a browser's. Subscribing a device again replaces it."""
        _check_endpoint(endpoint)
        _check_key(p256dh, P256DH_BYTES, "p256dh")
        _check_key(auth, AUTH_BYTES, "auth")
        added = await self.subscriptions.add(
            PushSubscription(
                id=new_id()[:12],
                account_id=account_id,
                endpoint=endpoint,
                p256dh=p256dh,
                auth=auth,
                label=shorten(label, LABEL_CHARS),
                created_at=utc_now(),
            )
        )
        await self.journal.publish(
            PushSubscribed(source=self.name, account_id=account_id, subscription_id=added.id, label=added.label)
        )
        return added

    async def devices(self, account_id: str) -> Sequence[PushSubscription]:
        return await self.subscriptions.of(account_id)

    async def unsubscribe(self, account_id: str, subscription_id: str) -> bool:
        """Turn notifications off for one of the devices of `account_id`; whether it had that device."""
        device = next((d for d in await self.subscriptions.of(account_id) if d.id == subscription_id), None)
        if device is None or not await self.subscriptions.remove(device.id):
            return False
        await self.journal.publish(
            PushUnsubscribed(source=self.name, account_id=account_id, subscription_id=device.id, label=device.label)
        )
        return True

    def viewing(self, account_id: str) -> None:
        """The page of `account_id`'s thread is in front of them: nothing rings on their devices for `VIEWING_S`, unless
        it says so again."""
        self._viewing[account_id] = time.monotonic() + VIEWING_S

    def _looking(self, account_id: str) -> bool:
        until = self._viewing.get(account_id)
        if until is None:
            return False
        if until > time.monotonic():
            return True
        del self._viewing[account_id]  # forgotten once it no longer holds
        return False

    async def _ring(self, person: PersonId, answer: AssistantTurn) -> None:
        """Notify the devices of `person` of a message Nestor wrote on their thread, unless they are looking at it; of a
        private one, only what may show of it. A push service that does not answer leaves the other devices notified; a
        device that takes none any more is forgotten."""
        account = self.account_of(person)
        if self.service is None or account is None or self._looking(account.id):  # they read it as it arrives
            return
        devices = await self.subscriptions.of(account.id)
        if not devices:
            return
        locale = account.locale or self.locale
        message = PushMessage(
            title=self.title,
            body=self._body(answer.text, answer.private, locale),
            url=THREAD,
            tag=answer.id,  # each message of an answer shows: one does not replace another
        )
        outcomes = await asyncio.gather(*(self._send(self.service, device, message) for device in devices))
        reached = tuple(d.id for d, o in zip(devices, outcomes, strict=True) if o is Pushed.SENT)
        failed = tuple(d.id for d, o in zip(devices, outcomes, strict=True) if o is None)
        if reached:
            await self.subscriptions.succeeded(reached, utc_now())
        if reached or failed:
            await self.journal.publish(
                PushSent(
                    source=self.name,
                    session=answer.address.session,
                    person=person,
                    account_id=account.id,
                    answer=answer.id,
                    reached=reached,
                    failed=failed,
                )
            )

    def _body(self, text: str, private: str | None, locale: Locale) -> str:
        if private is not None:
            return shorten(private, BODY_CHARS) or self.localizer.format(Message.of("push-private"), locale)
        return shorten(text, BODY_CHARS) or self.localizer.format(Message.of("push-files"), locale)

    async def _send(self, service: PushService, device: PushSubscription, message: PushMessage) -> Pushed | None:
        """What the device's push service did with it; `None` when it did not answer (the adapter logs it)."""
        try:
            pushed = await service.send(device, message)
        except ProviderError as error:
            log.debug("web push: %s did not take a notification: %s", device.id, error)
            return None
        if pushed is Pushed.GONE and await self.subscriptions.remove(device.id):
            await self.journal.publish(
                PushExpired(
                    source=self.name, account_id=device.account_id, subscription_id=device.id, label=device.label
                )
            )
        return pushed

    async def _listen(self, subscription: Subscription) -> None:
        async for event in subscription:
            if isinstance(event, AccountDisabled):  # its devices are its own: enabled again, none rings until turned on
                for device in await self.subscriptions.of(event.account_id):
                    await self.unsubscribe(event.account_id, device.id)
                continue
            # stopped from the thread: whoever stopped it is looking
            if not isinstance(event, AssistantTurn) or event.interrupted or self.web is None:
                continue
            if (person := self.web.person(event.address)) is not None:
                ring = asyncio.create_task(self._rung(person, event), name="web push: ring")
                self._rings.add(ring)
                ring.add_done_callback(self._rings.discard)

    async def _rung(self, person: PersonId, answer: AssistantTurn) -> None:
        async with self._ringing:
            try:
                await self._ring(person, answer)
            except Exception:  # a notification never stops the next one
                log.exception("web push: a notification failed")


def _check_endpoint(endpoint: str) -> None:
    try:
        parts = urllib.parse.urlsplit(endpoint)
    except ValueError:
        raise InvalidSubscription("the endpoint is not an address") from None
    if parts.scheme != "https" or not parts.hostname or len(endpoint) > ENDPOINT_CHARS:
        raise InvalidSubscription("the endpoint must be an https address")


def _check_key(value: str, size: int, name: str) -> None:
    try:
        raw = b64url_decode(value)
    except (binascii.Error, ValueError):
        raise InvalidSubscription(f"{name} is not base64url") from None
    if len(raw) != size or (name == "p256dh" and raw[0] != 4):
        raise InvalidSubscription(f"{name} is not a browser's key")
