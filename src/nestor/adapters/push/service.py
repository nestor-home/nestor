"""Web Push over HTTP (RFC 8030): each notification encrypted for its device (RFC 8291) and signed with Nestor's key
(RFC 8292), the key made once and kept in the vault. Only to push services on the internet, as the household's own
network is never reached on a browser's word."""

import logging
import time
import urllib.parse

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from nestor.adapters.common.http import HOME, open_client, retryable
from nestor.adapters.common.web import public_transport
from nestor.adapters.push.encryption import encrypt, public_point
from nestor.adapters.push.vapid import VALID_S, authorization
from nestor.core import Availability, ContractError, ProviderError, b64url, b64url_decode
from nestor.modules.connectors import CredentialVault
from nestor.modules.push import Pushed, PushMessage, PushService, PushSubscription

log = logging.getLogger(__name__)

VAULT = ("push", "vapid")  # the vault's owner and name of Nestor's key
TTL_S = 24 * 3600  # how long a push service keeps a notification for a device that is off
GONE = frozenset({404, 410})


class WebPushService(PushService):
    """`public_url`: the admin's address, given to push services as who to contact about Nestor's requests when it is
    https (else Nestor's site); `transport`: how it connects (public addresses only, by default)."""

    name = "web-push"

    def __init__(
        self,
        vault: CredentialVault,
        *,
        public_url: str | None = None,
        timeout_s: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._vault, self._timeout_s = vault, timeout_s
        self._subject = public_url if public_url and public_url.startswith("https://") else HOME
        self._transport = transport
        self._key: ec.EllipticCurvePrivateKey | None = None
        self._public = ""  # its public half, base64url
        self._client: httpx.AsyncClient | None = None
        self._services: dict[str, Availability] = {}  # by push service host: whether it answers
        self._signed: dict[
            str, tuple[str, float]
        ] = {}  # by push service origin: its signature, and until when it holds

    async def start(self) -> None:
        kept = await self._vault.get(*VAULT)
        if kept is not None:
            key = ec.derive_private_key(int.from_bytes(b64url_decode(kept["private_key"]), "big"), ec.SECP256R1())
        else:
            key = ec.generate_private_key(ec.SECP256R1())
            await self._vault.put(
                *VAULT, {"private_key": b64url(key.private_numbers().private_value.to_bytes(32, "big"))}
            )
            log.info("web push: made the key notifications are signed with")
        self._key, self._public = key, b64url(public_point(key))

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def application_server_key(self) -> str:
        self._started()
        return self._public

    async def send(self, subscription: PushSubscription, message: PushMessage) -> Pushed:
        key = self._started()
        body = encrypt(message.encoded(), b64url_decode(subscription.p256dh), b64url_decode(subscription.auth))
        parts = urllib.parse.urlsplit(subscription.endpoint)
        host = parts.netloc
        service = self._services.setdefault(
            host, Availability(log, lambda: f"{self.name} ({host})", "notifications for its devices are lost")
        )
        headers = {
            "Authorization": self._authorization(key, f"{parts.scheme}://{host}"),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(TTL_S),
            "Urgency": "high",  # a message to a person: delivered at once, even on a phone saving its battery
        }
        if self._client is None:
            self._client = open_client(timeout=self._timeout_s, transport=self._transport or public_transport())
        try:
            response = await self._client.post(subscription.endpoint, content=body, headers=headers)
        except httpx.HTTPError as error:
            service.lost(error)
            raise ProviderError(self.name, f"{host} could not be reached: {error}", transient=True) from None
        status = response.status_code
        if status in GONE:
            service.back()
            return Pushed.GONE
        if not response.is_success:
            service.lost(f"HTTP {status}")
            raise ProviderError(self.name, f"{host} answered HTTP {status}", transient=retryable(status))
        service.back()
        return Pushed.SENT

    def _authorization(self, key: ec.EllipticCurvePrivateKey, audience: str) -> str:
        """The signature for the push service at `audience`, signed again once less than half its time is left."""
        now = time.time()
        header, until = self._signed.get(audience, ("", 0.0))
        if until - now < VALID_S / 2:
            header, until = authorization(key, self._public, audience, self._subject, now=now), now + VALID_S
            self._signed[audience] = (header, until)
        return header

    def _started(self) -> ec.EllipticCurvePrivateKey:
        if self._key is None:
            raise ContractError("the web push service must be started first")
        return self._key
