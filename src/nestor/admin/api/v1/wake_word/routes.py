"""The household's wake word: one for every device, by default the assistant's name, with its variants and
sensitivity. A model trained elsewhere for it may be uploaded here with its format; until then devices spot the word
as keywords, with more false wakes. Changing the word drops a model trained for the old one. Devices are told at
once."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from nestor.admin.api.v1.errors import ApiError, not_found
from nestor.admin.api.v1.security import Caller, allowed
from nestor.admin.api.v1.wake_word.schemas import WakeModelIn, WakeWordIn, WakeWordOut
from nestor.admin.state import state
from nestor.modules.accounts import Scope
from nestor.modules.satellites import WakeModelTooLarge

router = APIRouter(tags=["wake-word"])
Manager = Annotated[Caller, Depends(allowed(Scope.SATELLITES_MANAGE, local=True))]


@router.get("/wake-word")
async def get_wake_word(request: Request, caller: Manager) -> WakeWordOut:
    nestor = state(request).nestor
    return WakeWordOut.of(nestor.wake_words.current, nestor.wake_words, nestor.pairing)


@router.put("/wake-word")
async def set_wake_word(request: Request, caller: Manager, body: WakeWordIn) -> WakeWordOut:
    """Every device listens for the word and its variants at that sensitivity from now on; a model trained for another
    word is dropped."""
    nestor = state(request).nestor
    wake = await nestor.wake_words.set_word(body.word, body.variants, body.sensitivity, by=caller.person)
    return WakeWordOut.of(wake, nestor.wake_words, nestor.pairing)


@router.put("/wake-word/model")
async def upload_wake_model(request: Request, caller: Manager, body: WakeModelIn) -> WakeWordOut:
    """A model trained for the household's word as it is now, in its format; it replaces the previous model."""
    nestor = state(request).nestor
    try:
        wake = await nestor.wake_words.add_model(body.model, body.format, by=caller.person)
    except WakeModelTooLarge:
        raise ApiError(422, "wake_model_too_large") from None
    return WakeWordOut.of(wake, nestor.wake_words, nestor.pairing)


@router.delete("/wake-word/model")
async def remove_wake_model(request: Request, caller: Manager) -> WakeWordOut:
    """Devices go back to spotting the word as keywords."""
    nestor = state(request).nestor
    try:
        wake = await nestor.wake_words.remove_model(by=caller.person)
    except KeyError:
        raise not_found("wake_model_unknown") from None
    return WakeWordOut.of(wake, nestor.wake_words, nestor.pairing)
