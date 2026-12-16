"""Voluntary Application Server Identification (RFC 8292): every request to a push service is signed with Nestor's
key, the one browsers subscribed with, so that only Nestor can notify its subscribers."""

import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from nestor.core import b64url

VALID_S = 12 * 3600  # how long a signature holds: at most 24 h (RFC 8292)


def authorization(key: ec.EllipticCurvePrivateKey, public_key: str, audience: str, subject: str, *, now: float) -> str:
    """The `Authorization` header of the requests to the push service at `audience` (its origin) for `VALID_S` from
    `now`: a JWT (ES256), with who to contact about Nestor's requests (`subject`, a `mailto:` or `https:` address),
    and the key that checks it (`public_key`, base64url)."""
    claims = {"aud": audience, "exp": int(now) + VALID_S, "sub": subject}
    signed = ".".join(
        b64url(json.dumps(part, separators=(",", ":")).encode()) for part in ({"typ": "JWT", "alg": "ES256"}, claims)
    )
    r, s = decode_dss_signature(key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
    token = f"{signed}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={token}, k={public_key}"
