"""Message encryption for Web Push (RFC 8291), in the `aes128gcm` content coding (RFC 8188): only the device that
subscribed can read a notification, never the push service that carries it."""

import base64
import os

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from nestor.core import ContractError
from nestor.modules.push import MAX_PAYLOAD

RECORD_SIZE = 4096
SALT_BYTES = 16
PADDING_DELIMITER = b"\x02"  # the last (here, only) record


def b64url_decode(value: str) -> bytes:
    """Base64url as browsers give it, padded or not."""
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def b64url(data: bytes) -> str:
    """Base64url without padding, as JWT and Web Push write it."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def public_point(key: ec.EllipticCurvePrivateKey) -> bytes:
    """The public half of a P-256 key, as an uncompressed point (65 bytes)."""
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """`plaintext` encrypted for the device whose public key is `ua_public` and whose secret is `auth_secret`, in one
    record: the body of the push request. A fresh key pair and salt each time (`sender` and `salt` are given only to
    reproduce a known message). `ContractError` for a message over what a push service takes, or keys that are not a
    browser's."""
    if len(plaintext) > MAX_PAYLOAD:
        raise ContractError(f"a notification takes at most {MAX_PAYLOAD} bytes, not {len(plaintext)}")
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(SALT_BYTES)
    try:
        device = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    except ValueError:
        raise ContractError("the device's key is not a P-256 point") from None
    as_public = public_point(sender)
    shared = sender.exchange(ec.ECDH(), device)
    ikm = _hkdf(shared, salt=auth_secret, info=b"WebPush: info\x00" + ua_public + as_public, length=32)
    key = _hkdf(ikm, salt=salt, info=b"Content-Encoding: aes128gcm\x00", length=16)
    nonce = _hkdf(ikm, salt=salt, info=b"Content-Encoding: nonce\x00", length=12)
    header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return header + AESGCM(key).encrypt(nonce, plaintext + PADDING_DELIMITER, None)


def _hkdf(material: bytes, *, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(material)
