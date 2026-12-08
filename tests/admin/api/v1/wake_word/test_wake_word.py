from pathlib import Path

import httpx

from nestor.core import Capability
from nestor.modules.accounts import Role
from nestor.modules.satellites import DeclaredCapability, Device, Manifest, WakeEngine, WakeWordReport
from nestor.modules.satellites.wake_words import MODEL_MAX
from nestor.testing.satellites import SOFTWARE, RecordingDevice, pair_by_code

from ....harness import Api, Harness

SPEAKER = Manifest(
    Device("enceinte-salon", "pi", "salon"),
    (DeclaredCapability(Capability("audio.capture")), DeclaredCapability(Capability("audio.playback"))),
    software=SOFTWARE,
)
MODEL = b"a model trained for Hey Richie"


async def upload(api: Api, format: str, model: bytes = MODEL) -> httpx.Response:
    """The model as the request's body, as it is."""
    headers = {"X-CSRF-Token": api.csrf, "Content-Type": "application/octet-stream"}
    return await api.client.request(
        "PUT", "/api/v1/wake-word/model", params={"format": format}, content=model, headers=headers
    )


async def test_the_household_word_its_variants_sensitivity_and_model(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        api = await admin.api()

        first = (await api.get("/api/v1/wake-word")).json()
        assert first == {"word": "Richie", "variants": [], "sensitivity": "balanced", "default_word": "Richie",
                         "model": None}  # fmt: skip

        changed = await api.put(
            "/api/v1/wake-word", {"word": "Hey Richie", "variants": ["Hey Ritchie", "hey richie"], "sensitivity": "low"}
        )
        assert (changed.json()["word"], changed.json()["variants"], changed.json()["sensitivity"]) == (
            "Hey Richie",
            ["Hey Ritchie"],
            "low",
        )
        assert (await api.put("/api/v1/wake-word", {"word": "Richie", "sensitivity": 0.7})).status_code == 422

        assert (await upload(api, "LiveKit v2")).status_code == 422
        added = await upload(api, "livekit-v2")
        assert added.status_code == 200
        model = added.json()["model"]
        assert (model["format"], model["word"], model["size"]) == ("livekit-v2", "Hey Richie", len(MODEL))
        assert admin.nestor.wake_words.current.sensitivity == "low", "a model leaves the sensitivity as it was"

        too_large = await upload(api, "livekit-v2", b"x" * (MODEL_MAX + 1))
        assert too_large.status_code == 413 and too_large.json()["error"]["code"] == "wake_model_too_large"
        assert admin.nestor.wake_words.current.model is not None
        assert admin.nestor.wake_words.current.model.size == len(MODEL)

        removed = await api.delete("/api/v1/wake-word/model")
        assert removed.status_code == 200 and removed.json()["model"] is None
        again = await api.delete("/api/v1/wake-word/model")
        assert again.status_code == 404 and again.json()["error"]["code"] == "wake_model_unknown"


async def test_each_satellite_says_how_it_listens_for_the_household_word(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        pairing = admin.nestor.pairing
        await pair_by_code(pairing, SPEAKER)
        api = await admin.api()
        (silent,) = (await api.get("/api/v1/satellites")).json()["paired"]
        assert silent["wake"] is None, "it has not said yet"

        report = WakeWordReport(word="richie", engine=WakeEngine.KEYWORDS, error="no engine for livekit-v2")
        with pairing.online(SPEAKER.device.id, RecordingDevice(), SPEAKER):
            await pairing.reported(SPEAKER.device.id, report)
        said = (await api.get(f"/api/v1/satellites/{SPEAKER.device.id}")).json()["wake"]
        assert said == {"engine": "keywords", "word": "richie", "same_word": True, "error": "no engine for livekit-v2"}

        await api.put("/api/v1/wake-word", {"word": "Jeeves", "sensitivity": "balanced"})
        (behind,) = (await api.get("/api/v1/satellites")).json()["paired"]
        assert behind["wake"]["same_word"] is False, "it still listens for the old word"


async def test_a_member_may_neither_read_nor_change_the_wake_word(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        api = await admin.api("mathilde")
        assert (await api.get("/api/v1/wake-word")).status_code == 403
        assert (await api.put("/api/v1/wake-word", {"word": "Jeeves", "sensitivity": "balanced"})).status_code == 403
        assert (await upload(api, "livekit-v2")).status_code == 403
        assert admin.nestor.wake_words.current.word == "Richie"
