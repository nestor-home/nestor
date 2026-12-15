"""Notifications on the caller's devices (`agent.chat`): what Nestor writes on their thread on the web rings there.
Each account sees and turns off only its own devices. Needs a `web` channel and `NESTOR_SECRET_KEY` (the key that signs
every notification is kept in the vault); a browser needs https (or localhost) and, on an iPhone, the admin added to
the home screen."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from nestor.admin.api.v1.errors import ApiError, not_found
from nestor.admin.api.v1.push.schemas import PushDeviceIn, PushDeviceOut, PushOut
from nestor.admin.api.v1.security import Caller, allowed
from nestor.admin.state import state
from nestor.modules.accounts import Scope
from nestor.modules.push import InvalidSubscription

router = APIRouter(tags=["push"])
Reader = Annotated[Caller, Depends(allowed(Scope.AGENT_CHAT))]


def owner(caller: Reader) -> str:
    """The caller's account, 403 for one that is no one of the household: nothing is written to it."""
    if caller.person is None or caller.account_id is None:
        raise ApiError(403, "chat_needs_person")
    return caller.account_id


Owner = Annotated[str, Depends(owner)]


@router.get("/push")
async def get_push(request: Request, caller: Reader) -> PushOut:
    push = state(request).nestor.push
    return PushOut(public_key=push.public_key, unavailable=push.unavailable)


@router.get("/push/devices")
async def list_push_devices(request: Request, account: Owner) -> list[PushDeviceOut]:
    """The caller's devices that take notifications, oldest first."""
    return [PushDeviceOut.of(d) for d in await state(request).nestor.push.devices(account)]


@router.post("/push/devices", status_code=201)
async def add_push_device(request: Request, account: Owner, body: PushDeviceIn) -> PushDeviceOut:
    """Turn notifications on for the device the browser subscribed from; subscribing it again replaces it."""
    push = state(request).nestor.push
    if push.unavailable is not None:
        raise ApiError(409, "push_unavailable")
    try:
        added = await push.subscribe(
            account, endpoint=body.endpoint, p256dh=body.keys.p256dh, auth=body.keys.auth, label=body.label
        )
    except InvalidSubscription:
        raise ApiError(400, "push_subscription_invalid") from None
    return PushDeviceOut.of(added)


@router.delete("/push/devices/{device_id}", status_code=204)
async def remove_push_device(request: Request, account: Owner, device_id: str) -> Response:
    """Turn notifications off for one of the caller's devices."""
    if not await state(request).nestor.push.unsubscribe(account, device_id):
        raise not_found("push_device_unknown")
    return Response(status_code=204)
