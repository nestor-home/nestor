"""Base64url, as JWT, Web Push and signed links write it: without padding, read back padded or not."""

import base64


def b64url(data: bytes) -> str:
    """`data` in base64url, without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(text: str) -> bytes:
    """Base64url, padded or not; `binascii.Error` (a `ValueError`) for anything else."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
