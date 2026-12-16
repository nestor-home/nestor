"""A device that takes Nestor's notifications, and what one says."""

import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

MAX_PAYLOAD = 3993  # bytes of a message once encoded: a push service takes 4096, encryption adds 103 (RFC 8291)


class PushUnavailable(StrEnum):
    """Why notifications cannot be turned on."""

    NO_WEB = "no_web"  # no web channel: nobody has a thread to be notified of
    NO_SECRET_KEY = "no_secret_key"  # no NESTOR_SECRET_KEY: nowhere to keep the key that signs every notification


class Pushed(StrEnum):
    """What a push service did with a notification."""

    SENT = "sent"  # it took it, for the device
    GONE = "gone"  # the device no longer takes any (404, 410): the subscription expired or was revoked there


@dataclass(frozen=True, slots=True, kw_only=True)
class PushSubscription:
    """A device an account turned notifications on for (RFC 8030): where its browser's push service takes messages for
    it (`endpoint`, https), the keys its browser decrypts them with (`p256dh`, its P-256 public key, and `auth`, a
    16-byte secret, both base64url as the browser gives them), and what the person knows it by (`label`)."""

    id: str
    account_id: str
    endpoint: str
    p256dh: str
    auth: str
    label: str
    created_at: datetime
    last_success_at: datetime | None = None  # when its push service last took a notification


@dataclass(frozen=True, slots=True, kw_only=True)
class PushMessage:
    """A notification, as the admin's service worker shows it: who writes (`title`), what (`body`), the page a click
    opens (`url`), and what it replaces on the device (`tag`: a later message of the same turn)."""

    title: str
    body: str
    url: str
    tag: str

    def encoded(self) -> bytes:
        return json.dumps(
            {"title": self.title, "body": self.body, "url": self.url, "tag": self.tag}, ensure_ascii=False
        ).encode()
