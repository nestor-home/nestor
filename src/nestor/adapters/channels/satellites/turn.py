"""A TURN server in the process, for the conformance suite: what proves a device gathers with the servers the core
gave it (R1), and lets the suite's own connections go through a relay only.

TURN over UDP (RFC 8656), with long-term credentials made from a shared secret as coturn's `use-auth-secret` checks
them (`<expiry>:<label>`, HMAC-SHA1 in base64): it allocates a relayed address, takes permissions and channels, relays
both ways, and answers STUN binding requests. It notes the username of every allocation (`allocated`). Nothing else:
no TCP or TLS, no quotas, one nonce for its lifetime.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import secrets
import struct
import time
from dataclasses import dataclass, field
from typing import Any

from aioice import stun
from aioice.turn import make_integrity_key

REALM = "nestor-conformance"
LIFETIME_S = 600
type Address = tuple[str, int]


def password(secret: str, username: str) -> str | None:
    """The credential coturn expects for `username`, made from `secret`; `None` once it expired."""
    expiry, _, _ = username.partition(":")
    if not expiry.isdigit() or int(expiry) < time.time():
        return None
    return base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()


@dataclass(eq=False)
class _Allocation:
    client: Address
    username: str
    relay: asyncio.DatagramTransport
    permitted: set[str] = field(default_factory=set)  # peers' IP addresses
    channels: dict[int, Address] = field(default_factory=dict)

    @property
    def relayed(self) -> Address:
        return self.relay.get_extra_info("sockname")[:2]


class _Relayed(asyncio.DatagramProtocol):
    """The relayed address of one allocation: what a permitted peer sends goes back to the client."""

    def __init__(self, server: "TurnServer", client: Address) -> None:
        self._server, self._client = server, client

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self._server.from_peer(self._client, data, addr[:2])


class TurnServer(asyncio.DatagramProtocol):
    def __init__(self, secret: str, host: str = "127.0.0.1") -> None:
        self.secret, self.host = secret, host
        self.allocated: list[str] = []  # the username of each allocation, in order
        self._allocations: dict[Address, _Allocation] = {}
        self._nonce = secrets.token_hex(8).encode()
        self._transport: asyncio.DatagramTransport | None = None
        self._pending: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=(self.host, 0))

    @property
    def port(self) -> int:
        assert self._transport is not None
        return self._transport.get_extra_info("sockname")[1]

    def relayed(self, username: str) -> set[Address]:
        """The relayed addresses allocated with `username`."""
        return {a.relayed for a in self._allocations.values() if a.username == username}

    def close(self) -> None:
        for task in self._pending:
            task.cancel()
        for allocation in self._allocations.values():
            allocation.relay.close()
        self._allocations.clear()
        if self._transport is not None:
            self._transport.close()

    def datagram_received(self, data: bytes, addr: Any) -> None:
        client: Address = addr[:2]
        if data and 0x40 <= data[0] <= 0x7F:  # ChannelData
            if len(data) >= 4 and (allocation := self._allocations.get(client)):
                number, length = struct.unpack("!HH", data[:4])
                if (peer := allocation.channels.get(number)) and peer[0] in allocation.permitted:
                    allocation.relay.sendto(data[4 : 4 + length], peer)
            return
        try:
            message = stun.parse_message(data)
        except ValueError:
            return
        if message.message_class is stun.Class.INDICATION and message.message_method is stun.Method.SEND:
            allocation = self._allocations.get(client)
            peer = message.attributes.get("XOR-PEER-ADDRESS")
            if allocation and peer and peer[0] in allocation.permitted:
                allocation.relay.sendto(message.attributes.get("DATA", b""), peer)
        elif message.message_class is stun.Class.REQUEST:
            task = asyncio.ensure_future(self._request(message, client))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)

    def from_peer(self, client: Address, data: bytes, peer: Address) -> None:
        allocation = self._allocations.get(client)
        if allocation is None or peer[0] not in allocation.permitted or self._transport is None:
            return
        number = next((n for n, bound in allocation.channels.items() if bound == peer), None)
        if number is not None:
            self._transport.sendto(struct.pack("!HH", number, len(data)) + data, client)
            return
        indication = stun.Message(stun.Method.DATA, stun.Class.INDICATION)
        indication.attributes["XOR-PEER-ADDRESS"] = peer
        indication.attributes["DATA"] = data
        self._transport.sendto(bytes(indication), client)

    async def _request(self, request: stun.Message, client: Address) -> None:
        if request.message_method is stun.Method.BINDING:
            self._answer(request, client, {"XOR-MAPPED-ADDRESS": client})
            return
        username = request.attributes.get("USERNAME")
        known = password(self.secret, username) if isinstance(username, str) else None
        key = make_integrity_key(username, REALM, known) if isinstance(username, str) and known else None
        if not isinstance(username, str) or key is None or not request.check_message_integrity(key):
            self._answer(request, client, {"ERROR-CODE": (401, "Unauthorized"), "REALM": REALM, "NONCE": self._nonce})
            return
        allocation = self._allocations.get(client)
        match request.message_method:
            case stun.Method.ALLOCATE:
                if allocation is None:
                    allocation = await self._allocate(client, username)
                attributes = {"XOR-RELAYED-ADDRESS": allocation.relayed, "LIFETIME": LIFETIME_S,
                              "XOR-MAPPED-ADDRESS": client}  # fmt: skip
            case _ if allocation is None:
                attributes = {"ERROR-CODE": (437, "Allocation Mismatch")}
            case stun.Method.REFRESH:
                lifetime = request.attributes.get("LIFETIME", LIFETIME_S)
                if lifetime == 0:
                    allocation.relay.close()
                    del self._allocations[client]
                attributes = {"LIFETIME": min(lifetime, LIFETIME_S)}
            case stun.Method.CREATE_PERMISSION if peer := request.attributes.get("XOR-PEER-ADDRESS"):
                allocation.permitted.add(peer[0])
                attributes = {}
            case stun.Method.CHANNEL_BIND if (peer := request.attributes.get("XOR-PEER-ADDRESS")) and (
                number := request.attributes.get("CHANNEL-NUMBER")
            ):
                allocation.channels[number] = peer
                allocation.permitted.add(peer[0])
                attributes = {}
            case _:  # an unknown method, or one missing what it needs
                attributes = {"ERROR-CODE": (400, "Bad Request")}
        self._answer(request, client, attributes, key)

    async def _allocate(self, client: Address, username: str) -> _Allocation:
        loop = asyncio.get_running_loop()
        relay, _ = await loop.create_datagram_endpoint(lambda: _Relayed(self, client), local_addr=(self.host, 0))
        if allocation := self._allocations.get(client):  # a retransmission allocated meanwhile
            relay.close()
            return allocation
        allocation = self._allocations[client] = _Allocation(client, username, relay)
        self.allocated.append(username)
        return allocation

    def _answer(
        self, request: stun.Message, client: Address, attributes: dict[str, Any], key: bytes | None = None
    ) -> None:
        kind = stun.Class.ERROR if "ERROR-CODE" in attributes else stun.Class.RESPONSE
        answer = stun.Message(request.message_method, kind, request.transaction_id, attributes)
        if key is not None:
            answer.add_message_integrity(key)
        else:
            answer.add_fingerprint()
        if self._transport is not None:
            with contextlib.suppress(OSError):
                self._transport.sendto(bytes(answer), client)
