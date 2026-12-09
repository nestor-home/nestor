"""How every peer reaches the core live (`IceServers`): the STUN and TURN servers of WebRTC.

The core alone decides them, and gives them to every peer: each satellite (`welcome.ice`, then `intent.ice` halfway
through its credentials' life, R1), each browser of the admin before its offer, and its own connections (R2). A TURN
server relays a connection when the peers have no direct path (the core in a container, behind a NAT, watched from
another network). Its credentials are made for each peer from a secret shared with the server (the TURN REST scheme:
coturn's `use-auth-secret`), so that no peer ever holds a lasting secret; fixed ones are for a server that knows no
other. Without servers, peers reach the core directly, on the same network.
"""

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass, field
from enum import StrEnum

from nestor.core import ContractError
from nestor.modules.satellites.wire import IceServer

TTL_S = 86_400  # how long credentials made from the secret last
CORE_PEER = "nestor"  # whose credentials the core's own connections use


def turn_credential(secret: str, username: str) -> str:
    """The credential a TURN server sharing `secret` expects for `username` (coturn's `use-auth-secret`): its
    HMAC-SHA1, in base64."""
    return base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()


class IceRelay(StrEnum):
    """Whether a TURN server relays connections that have no direct path, and with which credentials."""

    NONE = "none"  # none: peers reach the core directly, or not at all
    SECRET = "secret"  # credentials made for each peer from a shared secret, lasting `ttl_s`
    FIXED = "fixed"  # the same credentials for every peer


@dataclass(frozen=True, slots=True, kw_only=True)
class IceServers:
    """`stun` and `turn` are WebRTC URLs (`stun:host:port`, `turn:host:port?transport=udp`); a TURN server takes a
    `secret` shared with it, or a fixed `username` and `credential`."""

    stun: str | None = None
    turn: tuple[str, ...] = ()
    secret: str | None = field(default=None, repr=False)
    username: str | None = None
    credential: str | None = field(default=None, repr=False)
    ttl_s: int = TTL_S

    def __post_init__(self) -> None:
        if (self.username is None) != (self.credential is None):
            raise ContractError("a TURN username and its credential go together")
        given = (self.secret is not None) + (self.username is not None)
        if not self.turn and given:
            raise ContractError("TURN credentials need a TURN server")
        if self.turn and given != 1:
            raise ContractError("a TURN server takes a shared secret, or a username and a credential: one of them")
        if self.ttl_s <= 0:
            raise ContractError("credentials last a positive number of seconds")

    @property
    def relay(self) -> IceRelay:
        if not self.turn:
            return IceRelay.NONE
        return IceRelay.SECRET if self.secret is not None else IceRelay.FIXED

    @property
    def renew_s(self) -> float | None:
        """How often a linked peer is given fresh credentials (halfway through their life); `None` when they never
        expire."""
        return self.ttl_s / 2 if self.secret is not None else None

    def servers(self, peer: str) -> tuple[IceServer, ...]:
        """The servers `peer` uses (a device's id, an account's, or `CORE_PEER`), with credentials of its own when
        they are made from the secret: `<expiry, unix seconds>:<peer>`, signed with HMAC-SHA1."""
        found = [IceServer(urls=(self.stun,))] if self.stun else []
        if self.secret is not None:
            username = f"{int(time.time()) + self.ttl_s}:{peer}"
            found.append(
                IceServer(urls=self.turn, username=username, credential=turn_credential(self.secret, username))
            )
        elif self.turn:
            found.append(IceServer(urls=self.turn, username=self.username, credential=self.credential))
        return tuple(found)


DIRECT = IceServers()  # no server: every peer reaches the core directly
