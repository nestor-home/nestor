"""What the core's WebRTC connections share, with aiortc: the ICE servers they gather with (R2), and whether one came
up in time (`ESTABLISH_S`). aiortc takes the first STUN and the first TURN URL it can use (UDP or TCP, TLS over TCP)."""

import asyncio
from collections.abc import Iterable
from enum import StrEnum

from aiortc import RTCConfiguration, RTCIceServer, RTCIceTransportPolicy, RTCPeerConnection

from nestor.modules.satellites import wire

ENDED = ("failed", "closed")


class Reached(StrEnum):
    """How a connection's establishment ended."""

    UP = "up"
    UNREACHABLE = "unreachable"  # it failed, or was not up in time: its peers have no path to each other
    CLOSED = "closed"  # closed on this side before it was up: no verdict on the path


def ice_servers(servers: Iterable[wire.IceServer]) -> list[RTCIceServer]:
    return [RTCIceServer(urls=list(s.urls), username=s.username, credential=s.credential) for s in servers]


def configuration(servers: Iterable[wire.IceServer], *, relay_only: bool = False) -> RTCConfiguration:
    """`relay_only`: gather relayed candidates alone, through the TURN server among `servers`."""
    policy = RTCIceTransportPolicy.RELAY if relay_only else RTCIceTransportPolicy.ALL
    return RTCConfiguration(iceServers=ice_servers(servers), iceTransportPolicy=policy)


async def established(connection: RTCPeerConnection, timeout_s: float = wire.ESTABLISH_S) -> Reached:
    """Whether `connection` is up within `timeout_s`."""
    try:
        async with asyncio.timeout(timeout_s):
            await _reaching(connection, ("connected", *ENDED))
    except TimeoutError:
        return Reached.UNREACHABLE
    match connection.connectionState:
        case "connected":
            return Reached.UP
        case "closed":
            return Reached.CLOSED
        case _:
            return Reached.UNREACHABLE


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
