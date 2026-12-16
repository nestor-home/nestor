"""Web Push over real HTTP: the message encrypted as RFC 8291 says (its published example), signed as RFC 8292 says,
read by the device alone, and what a push service answers. The push service here checks the signature as Google's,
Apple's and Mozilla's do, and refuses an unsigned or badly signed request (403)."""

import base64
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from nestor.adapters.push import WebPushService
from nestor.adapters.push.encryption import encrypt
from nestor.core import ProviderError
from nestor.modules.push import PushMessage, PushService, PushSubscription
from nestor.testing.connectors import MemoryVault
from nestor.testing.push import MESSAGE, TAKEN, PushServiceContract, subscription

from ..served import Asgi, Served


def b64(value: str) -> bytes:
    return base64.urlsafe_b64decode("".join(value.split()) + "=" * (-len("".join(value.split())) % 4))


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_a_message_is_encrypted_as_rfc_8291_says() -> None:
    """Appendix A of RFC 8291, byte for byte: the same keys and salt give the same push request."""
    as_private = ec.derive_private_key(
        int.from_bytes(b64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1()
    )
    body = encrypt(
        b64("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24"),
        b64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
        b64("BTBZMqHH6r4Tts7J_aSIgg"),
        sender=as_private,
        salt=b64("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert body == b64(
        """DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_
        yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"""
    )


@dataclass
class Device:
    """A browser that subscribed: its key pair and secret, and what it decrypted of the last notification."""

    key: ec.EllipticCurvePrivateKey
    auth: bytes
    shown: PushMessage | None = None

    def read(self, body: bytes) -> PushMessage:
        """As the browser does (RFC 8291 §3.4, RFC 8188): one record, padding delimiter last."""
        salt, size, as_public = body[:16], int.from_bytes(body[16:20], "big"), body[21 : 21 + body[20]]
        sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
        ua_public = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        ikm = hkdf(self.key.exchange(ec.ECDH(), sender), self.auth, b"WebPush: info\x00" + ua_public + as_public, 32)
        record = body[21 + body[20] :]
        assert len(record) <= size, "one record"
        plain = AESGCM(hkdf(ikm, salt, b"Content-Encoding: aes128gcm\x00", 16)).decrypt(
            hkdf(ikm, salt, b"Content-Encoding: nonce\x00", 12), record, None
        )
        assert plain.endswith(b"\x02"), "the last record's delimiter"
        return PushMessage(**json.loads(plain[:-1]))


def hkdf(material: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(material)


def signed(authorization: str, origin: str) -> bool:
    """Whether a request carries a VAPID signature this push service takes (RFC 8292): ES256 by the key it names,
    for this push service, for at most a day, with a contact."""
    try:
        scheme, rest = authorization.split(" ", 1)
        fields = dict(part.strip().split("=", 1) for part in rest.split(","))
        header, claims, signature = fields["t"].split(".")
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64(fields["k"]))
        raw = b64(signature)
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.verify(der, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    except (ValueError, KeyError, InvalidSignature):
        return False
    said = json.loads(b64(claims))
    return (
        scheme == "vapid"
        and json.loads(b64(header)) == {"typ": "JWT", "alg": "ES256"}
        and said["aud"] == origin
        and time.time() < said["exp"] <= time.time() + 24 * 3600
        and said["sub"].startswith(("https:", "mailto:"))
    )


class PushServer:
    """A push service: `/push/<status>/<device>` answers `status`, after checking the request is signed by the key
    devices subscribed with; the devices it took a notification for decrypt it."""

    def __init__(self) -> None:
        self.devices: dict[str, Device] = {}
        self.requests: list[dict[str, str]] = []
        self.key = ""  # the application server key devices subscribed with
        self.served = Served(lambda: self.app)

    @property
    def app(self) -> Asgi:
        async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] != "http":
                return
            body = b""
            while True:
                part = await receive()
                body += part.get("body", b"")
                if not part.get("more_body"):
                    break
            headers = {k.decode(): v.decode() for k, v in scope["headers"]}
            self.requests.append(headers)
            _, _, answer, device = scope["path"].split("/")
            origin = f"http://{headers['host']}"
            if not signed(headers.get("authorization", ""), origin) or not headers["authorization"].endswith(
                f"k={self.key}"
            ):
                status = 403
            elif headers.get("content-encoding") != "aes128gcm" or "ttl" not in headers:
                status = 400
            else:
                status = int(answer)
                if 200 <= status < 300:
                    self.devices[device].shown = self.devices[device].read(body)
            await send({"type": "http.response.start", "status": status, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        return app

    def subscribe(self, answer: int) -> PushSubscription:
        key = ec.generate_private_key(ec.SECP256R1())
        device = Device(key, auth=bytes(range(16)))
        name = f"d{len(self.devices)}"
        self.devices[name] = device
        public = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return subscription(
            endpoint=self.served.url(f"/push/{answer}/{name}"), p256dh=b64url(public), auth=b64url(device.auth)
        )


@pytest.fixture
async def push_server() -> AsyncIterator[PushServer]:
    server = PushServer()
    await server.served.start()
    try:
        yield server
    finally:
        await server.served.stop()


class TestWebPushService(PushServiceContract):
    @pytest.fixture(autouse=True)
    def _server(self, push_server: PushServer) -> None:
        self.server = push_server
        self.push = WebPushService(MemoryVault(), transport=httpx.AsyncHTTPTransport())

    def service(self) -> PushService:
        return self.push

    async def subscribed(self, answer: int) -> PushSubscription:
        self.server.key = self.push.application_server_key  # what the browser subscribed with
        return self.server.subscribe(answer)

    def shown(self, device: PushSubscription) -> PushMessage | None:
        return self.server.devices[device.endpoint.rsplit("/", 1)[-1]].shown


async def test_its_key_is_made_once_and_kept_in_the_vault(caplog: pytest.LogCaptureFixture) -> None:
    """Devices subscribed with its public half: a restart that made another would silence them all."""
    caplog.set_level(logging.DEBUG)
    vault = MemoryVault()
    async with WebPushService(vault) as first:
        key = first.application_server_key
    async with WebPushService(vault) as again:
        assert again.application_server_key == key
    [kept] = vault.entries.values()
    assert kept["private_key"] not in caplog.text and key not in caplog.text


async def test_it_never_reaches_the_households_network(push_server: PushServer) -> None:
    """The endpoint is a browser's word: one on the household's network (here, loopback) is refused, never asked."""
    async with WebPushService(MemoryVault()) as service:
        with pytest.raises(ProviderError):
            await service.send(push_server.subscribe(TAKEN), MESSAGE)
    assert push_server.requests == []
