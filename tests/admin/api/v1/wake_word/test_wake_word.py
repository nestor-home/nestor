import base64
from pathlib import Path

from nestor.core import Capability
from nestor.modules.accounts import Role
from nestor.modules.satellites import DeclaredCapability, Device, Manifest, WakeEngine
from nestor.testing.satellites import SOFTWARE, pair_by_code

from ....harness import Harness

SPEAKER = Manifest(
    Device("enceinte-salon", "pi", "salon"),
    (DeclaredCapability(Capability("audio.capture")), DeclaredCapability(Capability("audio.playback"))),
    software=SOFTWARE,
)
SCREEN = Manifest(Device("ecran-cuisine", "tablet", "cuisine"), (DeclaredCapability(Capability("text.display")),),
                  software=SOFTWARE)  # fmt: skip
MODEL = b"a model trained for Hey Richie"


def upload(format: str) -> dict[str, object]:
    return {"format": format, "model": base64.b64encode(MODEL).decode()}


async def test_the_household_word_its_variants_its_model_and_how_each_device_listens(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        speaker = await pair_by_code(admin.nestor.pairing, SPEAKER)
        await pair_by_code(admin.nestor.pairing, SCREEN)
        api = await admin.api()

        first = (await api.get("/api/v1/wake-word")).json()
        assert (first["word"], first["variants"], first["sensitivity"], first["default_word"], first["model"]) == (
            "Richie",
            [],
            0.5,
            "Richie",
            None,
        )
        assert [(d["device_id"], d["engine"], d["current"]) for d in first["devices"]] == [
            ("enceinte-salon", None, False)
        ], "a screen hears nothing: it has no word to listen for"

        changed = await api.put(
            "/api/v1/wake-word", {"word": "Hey Richie", "variants": ["Hey Ritchie", "hey richie"], "sensitivity": 0.6}
        )
        assert (changed.json()["word"], changed.json()["variants"], changed.json()["sensitivity"]) == (
            "Hey Richie",
            ["Hey Ritchie"],
            0.6,
        )
        too_keen = await api.put("/api/v1/wake-word", {"word": "Richie", "sensitivity": 1.5})
        assert too_keen.status_code == 422

        odd = await api.put("/api/v1/wake-word/model", upload("LiveKit v2"))
        assert odd.status_code == 422
        added = (await api.put("/api/v1/wake-word/model", upload("livekit-v2"))).json()["model"]
        assert (added["format"], added["word"], added["size"]) == ("livekit-v2", "Hey Richie", len(MODEL))

        await admin.nestor.wake_words.observed(speaker, "Hey Richie", WakeEngine.KEYWORDS, "no engine for livekit-v2")
        (device,) = (await api.get("/api/v1/wake-word")).json()["devices"]
        assert (device["engine"], device["current"], device["error"]) == ("keywords", True, "no engine for livekit-v2")

        removed = await api.delete("/api/v1/wake-word/model")
        assert removed.status_code == 200 and removed.json()["model"] is None
        again = await api.delete("/api/v1/wake-word/model")
        assert again.status_code == 404 and again.json()["error"]["code"] == "wake_model_unknown"


async def test_a_member_may_neither_read_nor_change_the_wake_word(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        api = await admin.api("mathilde")
        assert (await api.get("/api/v1/wake-word")).status_code == 403
        assert (await api.put("/api/v1/wake-word", {"word": "Jeeves", "sensitivity": 0.5})).status_code == 403
        assert admin.nestor.wake_words.current.word == "Richie"
