"""Voluntary Application Server Identification (RFC 8292): every request to a push service is signed with Nestor's
key, the one browsers subscribed with, so that only Nestor can notify its subscribers."""

import json
import time
import urllib.parse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from nestor.adapters.push.encryption import b64url, public_point

VALID_S = 12 * 3600  # how long a signature holds: at most 24 h (RFC 8292)


def authorization(key: ec.EllipticCurvePrivateKey, endpoint: str, subject: str, *, now: float | None = None) -> str:
    """The `Authorization` header of a request to `endpoint`: a JWT (ES256) for its push service, with who to contact
    about Nestor's requests (`subject`, a `mailto:` or `https:` address)."""
    parts = urllib.parse.urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(now or time.time()) + VALID_S, "sub": subject}
    signed = ".".join(
        b64url(json.dumps(part, separators=(",", ":")).encode()) for part in ({"typ": "JWT", "alg": "ES256"}, claims)
    )
    r, s = decode_dss_signature(key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
    token = f"{signed}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={token}, k={b64url(public_point(key))}"
