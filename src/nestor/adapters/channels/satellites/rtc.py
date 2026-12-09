"""What the core's WebRTC connections share, with aiortc: the ICE servers they gather with (R2), and whether one came
up in time (`ESTABLISH_S`). aiortc takes the first STUN and the first TURN URL it can use (UDP or TCP, TLS over TCP)."""

import asyncio
from collections.abc import Iterable

from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection

from nestor.modules.satellites import wire

ENDED = ("failed", "closed")


def ice_servers(servers: Iterable[wire.IceServer]) -> list[RTCIceServer]:
    return [RTCIceServer(urls=list(s.urls), username=s.username, credential=s.credential) for s in servers]


def configuration(servers: Iterable[wire.IceServer]) -> RTCConfiguration:
    return RTCConfiguration(iceServers=ice_servers(servers))


async def established(connection: RTCPeerConnection, timeout_s: float = wire.ESTABLISH_S) -> bool:
    """Whether `connection` is connected within `timeout_s`: `False` when it fails, closes or waits longer."""
    try:
        async with asyncio.timeout(timeout_s):
            await _reaching(connection, ("connected", *ENDED))
    except TimeoutError:
        return False
    return connection.connectionState == "connected"


async def ended(connection: RTCPeerConnection) -> None:
    """Until `connection` fails or closes."""
    await _reaching(connection, ENDED)


async def _reaching(connection: RTCPeerConnection, states: tuple[str, ...]) -> None:
    changed = asyncio.Event()
    note = changed.set
    connection.on("connectionstatechange", note)
    try:
        while connection.connectionState not in states:
            changed.clear()
            await changed.wait()
    finally:
        connection.remove_listener("connectionstatechange", note)
