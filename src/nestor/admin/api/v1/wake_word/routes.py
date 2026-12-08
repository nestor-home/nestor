"""The household's wake word: one for every device, by default the assistant's name, with its variants and
sensitivity. A model trained elsewhere for it may be uploaded here with its format, as the raw file; until then devices
spot the word as keywords, with more false wakes. Changing the word drops a model trained for the old one. Devices are
told at once; how each one listens is a field of the satellite (`GET /satellites`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from nestor.admin.api.v1.errors import ApiError, not_found
from nestor.admin.api.v1.security import Caller, allowed
from nestor.admin.api.v1.wake_word.schemas import WakeWordIn, WakeWordOut
from nestor.admin.state import state
from nestor.http import read_body
from nestor.modules.accounts import Scope
from nestor.modules.satellites.types import FORMAT_PATTERN
from nestor.modules.satellites.wake_words import MODEL_MAX

router = APIRouter(tags=["wake-word"])
Manager = Annotated[Caller, Depends(allowed(Scope.SATELLITES_MANAGE, local=True))]
MODEL_FILE = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}


@router.get("/wake-word")
async def get_wake_word(request: Request, caller: Manager) -> WakeWordOut:
    return WakeWordOut.of(state(request).nestor.wake_words)


@router.put("/wake-word")
async def set_wake_word(request: Request, caller: Manager, body: WakeWordIn) -> WakeWordOut:
    """Every device listens for the word and its variants at that sensitivity from now on; a model trained for another
    word is dropped."""
    words = state(request).nestor.wake_words
    await words.set_word(body.word, body.variants, body.sensitivity, by=caller.person)
    return WakeWordOut.of(words)


@router.put("/wake-word/model", openapi_extra=MODEL_FILE)
async def upload_wake_model(
    request: Request,
    caller: Manager,
    format: Annotated[str, Query(pattern=FORMAT_PATTERN, description="`livekit-v2`, `openwakeword`, or one's own")],
) -> WakeWordOut:
    """A model trained for the household's word as it is now, in its format, as the request's body (at most 20 MB);
    it replaces the previous model."""
    data = await read_body(request, MODEL_MAX)
    if data is None:
        raise ApiError(413, "wake_model_too_large")
    words = state(request).nestor.wake_words
    await words.add_model(data, format, by=caller.person)
    return WakeWordOut.of(words)


@router.delete("/wake-word/model")
async def remove_wake_model(request: Request, caller: Manager) -> WakeWordOut:
    """Devices go back to spotting the word as keywords."""
    words = state(request).nestor.wake_words
    try:
        await words.remove_model(by=caller.person)
    except KeyError:
        raise not_found("wake_model_unknown") from None
    return WakeWordOut.of(words)
