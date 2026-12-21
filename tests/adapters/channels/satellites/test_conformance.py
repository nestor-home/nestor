"""The black-box conformance suite, proven on the reference driver and on broken ones."""

import json
import sys

import pytest

from nestor.adapters.channels.satellites import server
from nestor.adapters.channels.satellites.conformance import Launch, check_satellite
from nestor.adapters.i18n import FluentLocalizer, catalogue_dirs
from nestor.core import Capability
from nestor.modules.satellites import Device, DeviceTool, Manifest, PairingMethod, ToolRisk, WakeEngine
from nestor.modules.satellites.types import DeclaredCapability
from nestor.testing.satellites import SOFTWARE, Finding

from .reference import Faults, ReferenceSatellite

MANIFEST = Manifest(
    Device("enceinte-cuisine", "raspberry-pi-4", "cuisine"),
    tuple(
        DeclaredCapability(Capability(name))
        for name in (
            "audio.capture",
            "audio.playback",
            "expression.emotion",
            "motion.head",
            "vision.person_detection",
            "device.identify",
            "device.acknowledge",
            "device.update",
            "text.display",
            "device.tools",
        )
    ),
    (PairingMethod.DISPLAY, PairingMethod.PROVISIONING),
    software=SOFTWARE,
    tools=(DeviceTool(name="nod", description="Nod once.", parameters={"type": "object"}, risk=ToolRisk.WRITE),),
)


SPEAKER = Manifest(
    Device("enceinte-salon", "raspberry-pi-zero", "salon"),
    (DeclaredCapability(Capability("audio.capture")), DeclaredCapability(Capability("audio.playback"))),
    software=SOFTWARE,
)
SENSOR = Manifest(Device("capteur-entree", "esp32", "entree"),
                  (DeclaredCapability(Capability("vision.person_detection")),), software=SOFTWARE)  # fmt: skip
ENGLISH = FluentLocalizer(catalogue_dirs(["nestor"]))
GATHERS = "gathers its WebRTC candidates with the servers the core gave it last, with its own credentials (R1)"
RENEWS = "makes its voice again with the servers of intent.ice while it rests (R1)"


def named(findings: list[Finding]) -> set[str]:
    """The checks, as an English reader sees them."""
    return {ENGLISH.format(f.check, "en") for f in findings}


async def test_a_confirmation_of_intent_listen_may_come_after_the_sound_it_opened() -> None:
    """W3: the microphone goes at once; its confirmation by the link may lag behind its first sound."""
    driver = ReferenceSatellite("", MANIFEST, faults=Faults(confirms_after_s=0.4))
    findings = await check_satellite(driver, deadline_s=10)
    assert findings.passed, findings.failures()


async def test_the_suite_hears_pings_answered_while_no_check_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """L4 on the suite's side: a device whose messages wait for a check still answers the core's pings in time."""
    monkeypatch.setattr(server, "PING_INTERVAL_S", 0.5)
    findings = await check_satellite(ReferenceSatellite("", MANIFEST), deadline_s=10)
    assert findings.passed, findings.failures()


async def test_a_satellite_without_a_wake_word_engine_conforms() -> None:
    """W7: which engines a device has is its own; one that wakes only by hand says `none` and still names the format."""
    driver = ReferenceSatellite("", MANIFEST, wake_engine=WakeEngine.NONE)
    findings = await check_satellite(driver, deadline_s=10)
    assert findings.passed, findings.failures()


async def test_the_reference_satellite_conforms() -> None:
    driver = ReferenceSatellite("", MANIFEST)
    findings = await check_satellite(driver, deadline_s=10)
    assert findings.passed, findings.failures()
    checks = named(findings.items)
    assert {
        "claims its token once its device code is typed (P2)",
        "opens its link with its token, a hello first, as the paired device (L1)",
        "receives the core's audio (A1, A2)",
        "confirms intent.listen right after the core's voice and sends its microphone audio (A1, W5)",
        "sends only silence before it is woken (W1)",
        "ignores intent.listen when it has not just played the core's voice (W5)",
        "sends only silence again once told to sleep (W4)",
        "acknowledges intent.text within 1 s",
        "forgets a refused token and pairs again (L2, P8)",
        "offers no audio when audio is not allowed (A1)",
        "keeps polling after a pending identify (I1)",
        "acknowledges intent.expression within 1 s",
        "acknowledges intent.identify within 1 s",
        "acknowledges intent.acknowledge heard within 1 s",
        "acknowledges intent.acknowledge done within 1 s",
        "acknowledges intent.acknowledge failed within 1 s",
        "acknowledges intent.update within 1 s",
        "acknowledges intent.attention glance within 1 s",
        "acknowledges intent.attention conversation within 1 s",
        "reports where its software stands (U1)",
        "never installs a version it did not report (U2)",
        "enrolled: reports where its software stands (U1)",
        "reconnects with the same token after the core closes its link (L5)",
        "pairs with the enrollment code of NESTOR_PAIRING_URI, no code typed (P3, P4)",
        "presents a refused enrollment code (used) only once (P5)",
        "falls back to a device code after its enrollment code is refused (wrong) (P5)",
        "waits for Retry-After when rate-limited (P6)",
        "says how it listens for the household's wake word once welcomed (W7)",
        "acknowledges intent.wake_word and listens for the new word (W7)",
        "names the format in its error and never fetches a model in a format no device reads (W7)",
        "answers a call of its tool nod with a result for that call within 10 s (D1)",
        "answers a call of a tool it never declared with an error (D2)",
        GATHERS,
        RENEWS,
    } <= checks
    assert driver.identified >= 2  # once pending, once paired


@pytest.mark.parametrize("manifest", [SPEAKER, SENSOR], ids=["speaker without a body", "sensor without audio"])
async def test_a_device_is_only_checked_on_what_it_declared(manifest: Manifest) -> None:
    findings = await check_satellite(ReferenceSatellite("", manifest), deadline_s=10)
    assert findings.passed, findings.failures()
    checks = named(findings.items)
    assert "acknowledges intent.expression within 1 s" not in checks
    assert not {"acknowledges intent.identify within 1 s", "keeps polling after a pending identify (I1)"} & checks
    assert "reports where its software stands (U1)" not in checks
    assert "answers a call of a tool it never declared with an error (D2)" not in checks
    assert ("receives the core's audio (A1, A2)" in checks) is (manifest is SPEAKER)
    assert ("sends only silence again once told to sleep (W4)" in checks) is (manifest is SPEAKER)
    assert ("acknowledges intent.attention conversation within 1 s" in checks) is (manifest is SPEAKER)
    assert ("says how it listens for the household's wake word once welcomed (W7)" in checks) is (manifest is SPEAKER)


async def test_a_driver_can_be_any_program() -> None:
    command = [sys.executable, "-m", "tests.adapters.channels.satellites.reference", "{url}", "{state}",
               json.dumps(SPEAKER.to_json())]  # fmt: skip
    findings = await check_satellite(command, deadline_s=15)
    assert "pairs with the enrollment code of NESTOR_PAIRING_URI, no code typed (P3, P4)" in named(findings.items)
    assert findings.passed, findings.failures()


async def test_a_driver_program_that_exits_is_reported() -> None:
    findings = await check_satellite([sys.executable, "-c", "pass"], deadline_s=1)
    assert named(findings.failures()) == {"asks to pair", "runs without crashing"}


@pytest.mark.parametrize(
    ("faults", "failing"),
    [
        (Faults(acks=False), "acknowledges intent.behavior within 1 s"),
        (Faults(says_hello=False), "opens its link with its token, a hello first, as the paired device (L1)"),
        (Faults(claims_token=False), "claims its token once its device code is typed (P2)"),
        (Faults(connects=False), "runs without crashing"),
        (Faults(honest_hello=False), "opens its link with its token, a hello first, as the paired device (L1)"),
        (Faults(valid_messages=False), "every message follows the schema"),
        (Faults(reconnects=False), "reconnects with the same token after the core closes its link (L5)"),
        (Faults(forgets_refused_token=False), "forgets a refused token and pairs again (L2, P8)"),
        (Faults(offers_unallowed_audio=True), "offers no audio when audio is not allowed (A1)"),
        (Faults(reads_uri=False), "pairs with the enrollment code of NESTOR_PAIRING_URI, no code typed (P3, P4)"),
        (Faults(falls_back=False), "falls back to a device code after its enrollment code is refused (wrong) (P5)"),
        (Faults(retries_refused=True), "presents a refused enrollment code (expired) only once (P5)"),
        (Faults(honours_retry_after=False), "waits for Retry-After when rate-limited (P6)"),
        (Faults(reports_update=False), "reports where its software stands (U1)"),
        (Faults(installs_unreported=True), "never installs a version it did not report (U2)"),
        (Faults(opens_unasked_media=True), "opens no media connection unless asked (M1)"),
        (Faults(ends_media=False), "ends the session when told (M2)"),
        (Faults(streams_asleep=True), "sends only silence before it is woken (W1)"),
        (Faults(listens_unprompted=True), "ignores intent.listen when it has not just played the core's voice (W5)"),
        (
            Faults(listens=False),
            "confirms intent.listen right after the core's voice and sends its microphone audio (A1, W5)",
        ),
        (Faults(sleeps=False), "sends only silence again once told to sleep (W4)"),
        (Faults(reports_wake_word=False), "says how it listens for the household's wake word once welcomed (W7)"),
        (Faults(follows_wake_word=False), "acknowledges intent.wake_word and listens for the new word (W7)"),
        (
            Faults(fetches_unreadable=True),
            "names the format in its error and never fetches a model in a format no device reads (W7)",
        ),
        (
            Faults(names_format=False),
            "names the format in its error and never fetches a model in a format no device reads (W7)",
        ),
        (Faults(answers_tools=False), "answers a call of its tool nod with a result for that call within 10 s (D1)"),
        (Faults(refuses_unknown_tools=False), "answers a call of a tool it never declared with an error (D2)"),
        (
            Faults(confirms_listen=False),
            "confirms intent.listen right after the core's voice and sends its microphone audio (A1, W5)",
        ),
        (Faults(uses_ice=False), GATHERS),
        (Faults(follows_ice=False), GATHERS),
        (Faults(renews_voice=False), RENEWS),
    ],
    ids=[
        "no acks",
        "no hello",
        "never claims",
        "crashes",
        "someone else's hello",
        "off-contract message",
        "no reconnection",
        "keeps a refused token",
        "offers audio unallowed",
        "ignores its pairing URI",
        "stuck on a refused code",
        "insists on a refused code",
        "ignores Retry-After",
        "silent about its software",
        "installs what it is told",
        "opens media unasked",
        "never ends media",
        "streams asleep",
        "listens unprompted",
        "never listens",
        "never sleeps",
        "silent about its wake word",
        "keeps its old wake word",
        "fetches a model it cannot read",
        "silent about the unread format",
        "never answers a tool call",
        "runs a tool it never declared",
        "never confirms a listening",
        "gathers without the core's servers",
        "keeps the welcome's servers",
        "keeps its voice on old servers",
    ],
)
async def test_a_broken_satellite_is_caught(faults: Faults, failing: str) -> None:
    findings = await check_satellite(ReferenceSatellite("", MANIFEST, faults=faults), deadline_s=3)
    assert failing in named(findings.failures())


async def test_an_observation_without_its_capability_is_off_contract() -> None:
    blind = Manifest(
        MANIFEST.device,
        tuple(c for c in MANIFEST.capabilities if c.name != "vision.person_detection"),
        software=SOFTWARE,
    )
    findings = await check_satellite(ReferenceSatellite("", blind, observe=True), deadline_s=4)
    assert "every message follows the schema" in named(findings.failures())


async def test_a_driver_that_never_pairs_fails_at_once() -> None:
    async def silent(_launch: Launch) -> None: ...

    findings = await check_satellite(silent, deadline_s=0.5)
    assert [ENGLISH.format(f.check, "en") for f in findings.failures()] == ["asks to pair"]


async def test_a_driver_without_enrollment_provisioning_is_caught() -> None:
    display_only = Manifest(SPEAKER.device, SPEAKER.capabilities, (PairingMethod.DISPLAY,), software=SOFTWARE)
    findings = await check_satellite(ReferenceSatellite("", display_only), deadline_s=3)
    assert "declares enrollment.provisioning (P1)" in named(findings.failures())
