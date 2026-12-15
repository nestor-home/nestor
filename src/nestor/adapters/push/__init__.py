"""Web Push, the standard every browser takes notifications by (RFC 8030, 8291, 8292): no provider, no SDK. Each
browser's push service (Google's, Apple's, Mozilla's) takes a notification encrypted for the device and signed with
Nestor's key, kept in the vault: without `NESTOR_SECRET_KEY`, there are no notifications.

Built on `cryptography` and `httpx`, which Nestor already depends on, rather than `pywebpush`: that library brings two
more HTTP clients (`requests`, `aiohttp`) and two packages of its own for these few dozen lines."""

from nestor.adapters.push.service import WebPushService

__all__ = ["WebPushService"]
