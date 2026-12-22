"""HTTP side of the satellite protocol `nestor.satellite/1`.

    POST  /satellites/pairings                         pairing.request     → 201 pairing.ticket
    POST  /satellites/pairings/{pairing_id}/enrollment pairing.enrollment  → 200 pairing.state
    GET   /satellites/pairings/{pairing_id}                                → 200 pairing.state
    WS    /satellites/{device_id}/link     hello (manifest, token) first   → welcome, then messages
    POST  /satellites/{device_id}/audio    Bearer token, SDP   → SDP answer {sdp, type, pc_id}
    PATCH /satellites/{device_id}/audio    Bearer token, ICE   → {status}
    POST  /satellites/{device_id}/media    Bearer token, {session, sdp, type} → SDP answer {sdp, type}
    GET   /satellites/{device_id}/wake-model/{sha256}  Bearer token → the household's wake word model (W7)

Errors follow `pairing.error`. The token comes once, with the first `approved` answer. A link whose
`hello` is late, off-contract or for another device is closed with 4400, one with a refused token
with 4401. Audio is for a device whose link is up and that was allowed audio; it can only renegotiate
its own peer connections. The wake word model is served to a device allowed `audio.capture`, only by the digest
of the household's current one (404 for any other). Wrong enrollment codes are counted per client address.
"""

import asyncio
import contextlib
import ipaddress
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from jsonschema import Draft202012Validator, SchemaError

from nestor.core import Capability, ContractError
from nestor.http import file_response
from nestor.modules.satellites import (
    AUDIO,
    AUDIO_CAPTURE,
    VIDEO_CAPTURE,
    EnrollmentRefused,
    Manifest,
    NotPending,
    Pairing,
    ProtocolUnsupported,
    Satellite,
    TooManyAttempts,
    TooManyPending,
    wire,
)

logger = logging.getLogger(__name__)

PENDING_RETRY_S = 30  # when too many devices wait: about the time a person takes to approve one
HELLO_DEADLINE_S = 10.0  # a link says hello within this (L2)


class Close(IntEnum):
    """Why the core closes a link (L2, L4, L5)."""

    STOPPING = 1001  # the core stops: reconnect
    OFF_CONTRACT = 4400  # `hello` late, off-contract or for another device
    TOKEN_REFUSED = 4401  # forget the token and pair again
    REPLACED = 4409  # a newer link of this device took over


class AudioOffers(ABC):
    """Where the audio of a linked device is negotiated (the voice); `PermissionError` refuses with 403."""

    @abstractmethod
    async def offer(self, device_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Answer the device's SDP offer: `{sdp, type, pc_id}`."""

    @abstractmethod
    async def patch(self, device_id: str, body: dict[str, Any]) -> None:
        """Add the device's ICE candidates to one of its own peer connections."""


type MediaOffer = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]  # `PermissionError` refuses with 403
type WakeModelFile = Callable[[str], Awaitable[bytes | None]]  # the current model's file by its digest, else `None`


@dataclass(eq=False, slots=True)
class Connection:
    """A device's accepted link, as the gateway holds it: its socket, what it may do, and why the core closed it, once
    it did (`None` while it is up, or when the device closed it)."""

    socket: WebSocket
    allowed: frozenset[Capability]
    closed_by: Close | None = None

    async def close(self, code: Close) -> None:
        self.closed_by = code
        await close_socket(self.socket, code)


type Linked = Callable[[Connection, Satellite, Manifest], Awaitable[None]]
type Refused = Callable[[str, Close, str], None]


class SatelliteGateway:
    """`on_link` holds the link of a device whose `hello` was accepted (its connection, the paired device, the manifest
    it said hello with) until it ends; `allowed` says what a paired
    device is granted (the voice may be missing); `refused` hears why a link was turned away."""

    def __init__(
        self,
        pairing: Pairing,
        *,
        on_link: Linked,
        allowed: Callable[[Satellite], frozenset[Capability]] = lambda satellite: satellite.capabilities,
        audio: AudioOffers | None = None,
        media: MediaOffer | None = None,
        wake_model: WakeModelFile | None = None,
        refused: Refused | None = None,
        hello_deadline_s: float = HELLO_DEADLINE_S,
    ) -> None:
        self._pairing = pairing
        self._on_link, self._allowed, self._audio, self._refused = on_link, allowed, audio, refused
        self._media = media
        self._wake_model = wake_model
        self._hello_deadline_s = hello_deadline_s
        self._links: dict[str, Connection] = {}  # device id → its link

    def install(self, app: FastAPI) -> None:
        app.add_api_route("/satellites/pairings", self._pair, methods=["POST"], status_code=201)
        app.add_api_route("/satellites/pairings/{pairing_id}/enrollment", self._enroll, methods=["POST"])
        app.add_api_route("/satellites/pairings/{pairing_id}", self._poll, methods=["GET"])
        app.add_api_websocket_route("/satellites/{device_id}/link", self._link)
        app.add_api_route("/satellites/{device_id}/audio", self._offer, methods=["POST", "PATCH"])
        app.add_api_route("/satellites/{device_id}/media", self._media_offer, methods=["POST"])
        app.add_api_route("/satellites/{device_id}/wake-model/{sha256}", self._wake_model_file, methods=["GET"])

    async def close(self) -> None:
        """Close every link (1001): its device reconnects once the core is back."""
        await asyncio.gather(*(link.close(Close.STOPPING) for link in self._links.values()))

    async def _pair(self, request: Request) -> Any:
        try:
            asked = wire.PairingRequest.from_json(await request.json())
            ticket = await self._pairing.request(
                asked.manifest, enrollment_code=asked.enrollment_code, method=asked.method, source=_client(request)
            )
        except Exception as error:
            return _refusal(error)
        logger.info("satellite pairing %s: %s", ticket.id, ticket.status.value)
        return wire.ticket_json(ticket)

    async def _enroll(self, pairing_id: str, request: Request) -> Any:
        try:
            proof = wire.EnrollmentProof.from_json(await request.json())
            state = await self._pairing.enroll(
                pairing_id, proof.enrollment_code, method=proof.method, source=_client(request)
            )
        except Exception as error:
            return _refusal(error)
        return wire.state_json(state)

    async def _poll(self, pairing_id: str) -> dict[str, Any]:
        return wire.state_json(self._pairing.poll(pairing_id))

    async def _link(self, socket: WebSocket, device_id: str) -> None:
        await socket.accept()
        greeted = await self._greet(socket, device_id)
        if greeted is None:
            return
        satellite, manifest = greeted
        allowed = self._allowed(satellite)
        if VIDEO_CAPTURE in allowed and not secure(socket.scope):  # M7: its token would travel in the clear
            logger.warning("satellites: %s links without TLS: it may not film", device_id)
            allowed -= {VIDEO_CAPTURE}
        if previous := self._links.get(device_id):
            await previous.close(Close.REPLACED)
        connection = self._links[device_id] = Connection(socket, allowed)
        try:
            await self._on_link(connection, satellite, manifest)
        finally:
            if self._links.get(device_id) is connection:
                del self._links[device_id]

    async def _greet(self, socket: WebSocket, device_id: str) -> tuple[Satellite, Manifest] | None:
        """The paired device behind the link's `hello`, as it now declares itself, and its manifest, or `None` once
        the link is closed (L1, L2)."""
        try:
            received = await asyncio.wait_for(socket.receive_text(), self._hello_deadline_s)
            hello = wire.decode(json.loads(received)).message
        except TimeoutError:
            return await self._turn_away(socket, device_id, Close.OFF_CONTRACT, "no hello in time")
        except WebSocketDisconnect:
            return None  # the device left before saying hello
        except (ContractError, ValueError, KeyError, RuntimeError) as error:
            return await self._turn_away(socket, device_id, Close.OFF_CONTRACT, str(error))
        if not isinstance(hello, wire.Hello):
            return await self._turn_away(socket, device_id, Close.OFF_CONTRACT, f"first {hello.message_type}")
        if hello.manifest.device.id != device_id:
            said = f"introduced as {hello.manifest.device.id}"
            return await self._turn_away(socket, device_id, Close.OFF_CONTRACT, said)
        if (malformed := _malformed_tool(hello.manifest)) is not None:
            return await self._turn_away(socket, device_id, Close.OFF_CONTRACT, malformed)
        satellite = self._pairing.authenticate(device_id, hello.token)
        if satellite is None:
            return await self._turn_away(socket, device_id, Close.TOKEN_REFUSED, "token refused")
        said = hello.manifest
        return satellite.declaring(said.names, said.software, said.protocol), said

    async def _turn_away(self, socket: WebSocket, device_id: str, code: Close, why: str) -> None:
        logger.warning("satellite %s: link closed (%d, %s)", device_id, code, why)
        if self._refused is not None:
            self._refused(device_id, code, why)
        await close_socket(socket, code)

    async def _offer(self, device_id: str, request: Request) -> Any:
        self._authenticate(device_id, request)
        link = self._links.get(device_id)
        if self._audio is None or link is None or not link.allowed & AUDIO:
            raise HTTPException(403, "audio needs this device's link up and audio allowed")
        body = await request.json()
        try:
            if request.method == "PATCH":
                await self._audio.patch(device_id, body)
                return {"status": "success"}
            return await self._audio.offer(device_id, body)
        except PermissionError as refusal:
            raise HTTPException(403, str(refusal)) from None

    async def _media_offer(self, device_id: str, request: Request) -> Any:
        """The device connects for a session the core asked it to open (M1)."""
        self._authenticate(device_id, request)
        if self._media is None or device_id not in self._links:
            raise HTTPException(403, "a media session needs this device's link up")
        try:
            return await self._media(device_id, await request.json())
        except PermissionError as refusal:
            raise HTTPException(403, str(refusal)) from None
        except (KeyError, ValueError) as error:
            raise HTTPException(422, f"not an offer: {error}") from None

    async def _wake_model_file(self, device_id: str, sha256: str, request: Request) -> Response:
        """The household's wake word model, for a device to check by its digest and keep (W7)."""
        satellite = self._authenticate(device_id, request)
        if AUDIO_CAPTURE not in self._allowed(satellite):
            raise HTTPException(403, "a wake word model is for a device allowed audio.capture")
        data = await self._wake_model(sha256) if self._wake_model is not None else None
        if data is None:
            raise HTTPException(404, "no such wake word model: ask for the one the core last gave")
        return file_response(data, "application/octet-stream", f"wake-model-{sha256}")

    def _authenticate(self, device_id: str, request: Request) -> Satellite:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        satellite = self._pairing.authenticate(device_id, token) if scheme.lower() == "bearer" and token else None
        if satellite is None:
            raise HTTPException(401, "pair this device first", headers={"WWW-Authenticate": 'Bearer realm="nestor"'})
        return satellite


def secure(scope: Mapping[str, Any]) -> bool:
    """Whether a link is safe for a device that films: over TLS (directly, or behind a proxy the server trusts with
    `X-Forwarded-Proto`), or from the core's own machine."""
    if scope.get("scheme") in ("wss", "https"):
        return True
    try:
        return ipaddress.ip_address((scope.get("client") or ("",))[0]).is_loopback
    except ValueError:
        return False


async def close_socket(socket: WebSocket, code: Close) -> None:
    """Close a link; nothing when it is closed already, or its device is gone (even unseen, without a handshake)."""
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await socket.close(code)


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _refusal(error: Exception) -> JSONResponse:
    match error:
        case TooManyAttempts(retry_after_s=wait):
            code, headers = "too_many_attempts", {"Retry-After": str(round(wait))}
            body = wire.error_json(code, str(error), retry_after_s=wait)
        case EnrollmentRefused(reason=reason):
            code, headers, body = "enrollment_refused", {}, wire.error_json("enrollment_refused", str(error),
                                                                             reason=reason)  # fmt: skip
        case TooManyPending():
            code, headers = "too_many_pending", {"Retry-After": str(PENDING_RETRY_S)}
            body = wire.error_json(code, str(error), retry_after_s=PENDING_RETRY_S)
        case NotPending() | ProtocolUnsupported():
            code = "not_pending" if isinstance(error, NotPending) else "protocol_unsupported"
            headers, body = {}, wire.error_json(code, str(error))
        case ContractError() | ValueError():
            code, headers, body = "invalid_request", {}, wire.error_json("invalid_request", str(error))
        case _:
            raise error
    return JSONResponse(body, status_code=wire.ERRORS[code], headers=headers)


def _malformed_tool(manifest: Manifest) -> str | None:
    """Why one of the tools `manifest` declares has parameters that are no JSON Schema, which every model provider
    would refuse in each turn of its room (D4); `None` when all are."""
    for tool in manifest.tools:
        try:
            Draft202012Validator.check_schema(tool.parameters)
        except SchemaError as error:
            return f"tool {tool.name}: parameters are not a JSON Schema: {error.message}"
    return None
