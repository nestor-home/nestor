"""Notifications on the caller's devices: whether they can be turned on, and the devices that take them."""

from datetime import datetime

from pydantic import BaseModel, Field

from nestor.admin.api.v1.shared import Input
from nestor.modules.push import ENDPOINT_CHARS, LABEL_CHARS, PushSubscription, PushUnavailable


class PushOut(BaseModel):
    """What a browser subscribes with (`applicationServerKey`), or why notifications cannot be turned on."""

    public_key: str | None
    unavailable: PushUnavailable | None


class PushKeysIn(Input):
    p256dh: str = Field(max_length=200)  # the browser's public key, base64url
    auth: str = Field(max_length=100)  # its secret, base64url


class PushDeviceIn(Input):
    """A browser's push subscription (`PushSubscription.toJSON()`), and what the person knows the device by."""

    endpoint: str = Field(max_length=ENDPOINT_CHARS)
    keys: PushKeysIn
    label: str = Field(default="", max_length=LABEL_CHARS)


class PushDeviceOut(BaseModel):
    id: str
    label: str
    endpoint: str  # the browser compares it with its own subscription to know itself
    created_at: datetime
    last_success_at: datetime | None  # when its push service last took a notification

    @classmethod
    def of(cls, device: PushSubscription) -> "PushDeviceOut":
        return cls(
            id=device.id,
            label=device.label,
            endpoint=device.endpoint,
            created_at=device.created_at,
            last_success_at=device.last_success_at,
        )
