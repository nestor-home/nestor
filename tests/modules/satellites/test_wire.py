import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from nestor.core import Capability, ContractError
from nestor.modules.behavior import Behavior, Expression
from nestor.modules.satellites import (
    TOOLS,
    Attention,
    Device,
    DeviceTool,
    Manifest,
    Meaning,
    PairingMethod,
    PairingState,
    PairingStatus,
    PairingTicket,
    SleepReason,
    ToolRisk,
    UpdateState,
    Wake,
    WakeEngine,
    wire,
)
from nestor.modules.satellites.types import MAX_TOOL_PARAMETERS, DeclaredCapability
from nestor.testing.satellites import SOFTWARE

MANIFEST = Manifest(
    Device("reachy-salon", "reachy-mini", "salon", brand="pollen-robotics"),
    (DeclaredCapability(Capability("audio.capture"), {"formats": ["opus/48000"]}),),
    software=SOFTWARE,
)
DIGEST = "a3f1" * 16
MODEL = wire.WakeModelFile(format="livekit-v2", sha256=DIGEST, size=7_000_000)
NOD = DeviceTool(name="nod", description="Nod the head once.", parameters={"type": "object", "properties": {}},
                 risk=ToolRisk.WRITE)  # fmt: skip
TOOLED = Manifest(
    Device("reachy-salon", "reachy-mini", "salon"), (DeclaredCapability(TOOLS),), software=SOFTWARE, tools=(NOD,)
)
KEYWORDS = wire.WakeSettings(word="Richie", variants=("Ritchie", "Richi"), sensitivity=0.5)
STUN = wire.IceServer(urls=("stun:turn.example.org:3478",))
TURN = wire.IceServer(
    urls=("turn:turn.example.org:3478?transport=udp", "turns:turn.example.org:5349?transport=tcp"),
    username="1796909043:reachy-salon",
    credential="vmDizRqn0T7ro33ndRqO0IBhgp8=",
)


def _intent(**changes: Any) -> wire.WakeWordIntent:
    fields: dict[str, Any] = {"word": "Richie", "variants": (), "sensitivity": 0.5, **changes}
    return wire.WakeWordIntent(**fields)


MESSAGES: list[wire.Message] = [
    wire.Hello(manifest=MANIFEST, token="nst1_test"),
    wire.Hello(manifest=TOOLED, token="nst1_test"),
    wire.ToolCallIntent(call_id="c-1", name="look_toward", arguments={"direction": "left", "speed": 0.5}),
    wire.ToolResult(call_id="c-1", output="turned left"),
    wire.ToolResult(call_id="c-1", output=""),
    wire.ToolResult(call_id="c-1", error="unknown direction 'behind'"),
    wire.Ack(of="intent-1"),
    wire.PersonObservation(count=2, confidence=0.9),
    wire.SpeechActivityObservation(active=True),
    wire.Welcome(device_id="reachy-salon", room="salon", capabilities=("text.display",)),
    wire.Welcome(
        device_id="reachy-salon",
        room="salon",
        capabilities=("audio.capture",),
        wake=KEYWORDS,
    ),
    wire.Welcome(
        device_id="reachy-salon",
        room="salon",
        capabilities=("audio.capture",),
        wake=wire.WakeSettings(word="Richie", variants=(), sensitivity=0.8, model=MODEL),
    ),
    wire.Welcome(device_id="reachy-salon", room="salon", capabilities=("audio.capture",), ice=(STUN, TURN)),
    wire.IceIntent(servers=(STUN, TURN)),
    wire.IceIntent(servers=()),
    _intent(word="Hé Richie", variants=("Hey Richie",), sensitivity=0.3, model=MODEL),
    _intent(),
    wire.WakeWordObservation(word="Richie", engine=WakeEngine.MODEL),
    wire.WakeWordObservation(word="Richie", engine=WakeEngine.KEYWORDS, error="the model failed its SHA-256 check"),
    wire.BehaviorIntent(behavior=Behavior.LISTENING),
    wire.ExpressionIntent(expression=Expression.JOY, intensity=0.7),
    wire.BeatIntent(),
    wire.IdentifyIntent(),
    wire.TextInput(text="Allume la cuisine"),
    wire.TextIntent(text="C'est fait.", final=False),
    wire.UpdateStatusReport(
        state=UpdateState.AVAILABLE, version="0.6.0", notes="https://github.com/nestor-home/x/releases/tag/v0.6.0"
    ),
    wire.UpdateStatusReport(state=UpdateState.CURRENT),
    wire.UpdateIntent(version="0.6.0"),
    wire.MediaOpenIntent(session="s1", video=True, audio=False, max_s=600),
    wire.MediaCloseIntent(session="s1"),
    wire.SnapshotIntent(),
    wire.SnapshotReport(of="intent-2", jpeg="/9j/4AAQSkZJRg=="),
    wire.WakeObservation(by=Wake.WORD, word="hey jarvis", score=0.87),
    wire.WakeObservation(by=Wake.MANUAL),
    wire.WakeObservation(by=Wake.LISTEN),
    wire.WakeCancelled(),
    wire.ListenIntent(),
    wire.AcknowledgeIntent(meaning=Meaning.DONE),
    wire.SleepIntent(reason=SleepReason.NO_SPEECH),
    wire.AttentionIntent(attention=Attention.CONVERSATION),
]


def validator(name: str) -> Any:
    published = wire.schemas()
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in published.values()
    )
    return Draft202012Validator(published[f"{name}.json"], registry=registry)


def test_every_message_type_is_covered_here() -> None:
    assert {m.message_type for m in MESSAGES} == set(wire.Message.types())


@pytest.mark.parametrize("message", MESSAGES, ids=lambda m: m.message_type)
def test_a_message_survives_the_wire_and_matches_its_published_schema(message: wire.Message) -> None:
    sent = json.loads(json.dumps(wire.encode(message, id="m-1")))
    received = wire.decode(sent)
    assert (received.message, received.id) == (message, "m-1")
    validator(message.message_type).validate(sent)


def test_a_manifest_keeps_the_parameters_of_its_capabilities() -> None:
    sent = wire.encode(wire.Hello(manifest=MANIFEST, token="nst1_test"))
    assert sent["payload"]["manifest"]["capabilities"] == [{"name": "audio.capture", "formats": ["opus/48000"]}]


def _with(message: wire.Message, **payload: Any) -> dict[str, Any]:
    data = wire.encode(message)
    data["payload"] = {**data["payload"], **payload}
    return data


def _model(**changes: Any) -> dict[str, Any]:
    """An `intent.wake_word` whose model is changed; a key changed to None is removed."""
    model = {**wire.encode(_intent(model=MODEL))["payload"]["model"], **changes}
    return _with(_intent(model=MODEL), model={k: v for k, v in model.items() if v is not None})


def _manifest(**changes: Any) -> dict[str, Any]:
    """The hello of MANIFEST, changed; a key changed to None is removed."""
    data = wire.encode(wire.Hello(manifest=MANIFEST, token="nst1_test"))
    changed = {**data["payload"]["manifest"], **changes}
    data["payload"]["manifest"] = {k: v for k, v in changed.items() if v is not None}
    return data


def _tools(*tools: dict[str, Any]) -> dict[str, Any]:
    """The hello of TOOLED, declaring `tools` instead of its own."""
    data = wire.encode(wire.Hello(manifest=TOOLED, token="nst1_test"))
    data["payload"]["manifest"]["tools"] = list(tools)
    return data


def _nod(**changes: Any) -> dict[str, Any]:
    return {**NOD.to_json(), **changes}


OFF_CONTRACT = {
    "empty typed text": _with(wire.TextInput(text="x"), text=""),
    "too long typed text": _with(wire.TextInput(text="x"), text="x" * 4001),
    "hello without a token": {**_manifest(), "payload": {"manifest": _manifest()["payload"]["manifest"]}},
    "out of bounds": _with(wire.ExpressionIntent(expression=Expression.JOY), intensity=1.5),
    "negative count": _with(wire.PersonObservation(count=1, confidence=0.5), count=-1),
    "boolean as a number": _with(wire.PersonObservation(count=1, confidence=0.5), count=True),
    "fractional count": _with(wire.PersonObservation(count=1, confidence=0.5), count=1.5),
    "text as a number": _with(wire.PersonObservation(count=1, confidence=0.5), confidence="high"),
    "unknown expression": _with(wire.ExpressionIntent(expression=Expression.JOY), expression="anger"),
    "unexpected field": _with(wire.Ack(of="x"), extra=1),
    "missing field": {**wire.encode(wire.Ack(of="x")), "payload": {}},
    "other protocol": _manifest(protocol="nestor.satellite/99"),
    "another protocol family": _manifest(protocol="acme/1"),
    "no pairing method": _manifest(pairing_methods=[]),
    "device id with a colon": _manifest(device={"id": "voice:salon", "model": "m", "room": "salon"}),
    "capability without a family": _manifest(capabilities=[{"name": "camera"}]),
    "unexpected manifest key": _manifest(firmware="1.2"),
    "no software": _manifest(software=None),
    "software as text": _manifest(software="nestor-reachy 0.1.0"),
    "software without a version": _manifest(software={"name": "nestor-reachy"}),
    "empty software version": _manifest(software={"name": "nestor-reachy", "version": ""}),
    "an update available without its version": _with(
        wire.UpdateStatusReport(state=UpdateState.CURRENT), state="available"
    ),
    "a current version named": _with(wire.UpdateStatusReport(state=UpdateState.CURRENT), version="0.6.0"),
    "an unknown update state": _with(wire.UpdateStatusReport(state=UpdateState.CURRENT), state="downloading"),
    "an update to no version": _with(wire.UpdateIntent(version="1.0.0"), version=""),
    "notes that are not https": _with(
        wire.UpdateStatusReport(state=UpdateState.AVAILABLE, version="0.6.0"), notes="javascript:alert(1)"
    ),
    "notes with nothing to install": _with(
        wire.UpdateStatusReport(state=UpdateState.CURRENT), notes="https://example.org/notes"
    ),
    "a wake word without its score": _with(wire.WakeObservation(by=Wake.MANUAL), by="word", word="hey"),
    "a word for a manual wake": _with(wire.WakeObservation(by=Wake.MANUAL), word="hey", score=0.5),
    "a word with a listening confirmed": _with(wire.WakeObservation(by=Wake.LISTEN), word="hey", score=0.5),
    "an empty wake word": _with(wire.WakeObservation(by=Wake.WORD, word="hey", score=0.5), word=""),
    "a wake score above 1": _with(wire.WakeObservation(by=Wake.WORD, word="hey", score=0.5), score=1.2),
    "a null wake word model": _with(_intent(), model=None),
    "a wake word intent without its variants": {
        **wire.encode(_intent()),
        "payload": {"word": "Richie", "sensitivity": 0.5},
    },
    "eleven variants": _with(_intent(), variants=[f"Richie {n}" for n in range(11)]),
    "a variant twice": _with(_intent(), variants=["Ritchie", "Ritchie"]),
    "an empty variant": _with(_intent(), variants=[""]),
    "variants as a string": _with(_intent(), variants="Ritchie"),
    "a sensitivity above 1": _with(_intent(), sensitivity=1.5),
    "a null wake word error": _with(wire.WakeWordObservation(word="Richie", engine=WakeEngine.KEYWORDS), error=None),
    "a null wake word": _with(_intent(), word=None),
    "a wake word longer than 64 characters": _with(_intent(), word="x" * 65),
    "an unknown wake word engine": _with(
        wire.WakeWordObservation(word="Richie", engine=WakeEngine.KEYWORDS), engine="microwakeword"
    ),
    "an empty wake word error": _with(wire.WakeWordObservation(word="Richie", engine=WakeEngine.KEYWORDS), error=""),
    "a model digest in capitals": _model(sha256=DIGEST.upper()),
    "a short model digest": _model(sha256=DIGEST[:63]),
    "an empty model": _model(size=0),
    "a model format in capitals": _model(format="LiveKit"),
    "a model format starting with a sign": _model(format="-livekit"),
    "a model without its format": _model(format=None),
    "a model with a field of its own": _model(url="https://example.org/model.onnx"),
    "a welcome whose wake word has a null model": _with(
        wire.Welcome(device_id="d", room="salon", capabilities=()),
        wake={"word": "Richie", "variants": [], "sensitivity": 0.5, "model": None},
    ),
    "a device sleeping for a reason of its own": _with(wire.SleepIntent(reason=SleepReason.ENDED), reason="cancelled"),
    "a tool result with an output and an error": _with(wire.ToolResult(call_id="c", output="ok"), error="failed"),
    "a tool result with neither": _with(wire.ToolResult(call_id="c", output="ok"), output=None),
    "a tool call whose arguments are not an object": _with(
        wire.ToolCallIntent(call_id="c", name="nod", arguments={}), arguments=["left"]
    ),
    "a tool call with no id": _with(wire.ToolCallIntent(call_id="c", name="nod", arguments={}), call_id=""),
    "a tool named in capitals": _tools(_nod(name="Nod")),
    "a sensitive tool": _tools(_nod(risk="sensitive")),
    "a tool whose parameters are not an object's": _tools(_nod(parameters={"type": "string"})),
    "a tool with no description": _tools(_nod(description="")),
    "a tool with a key of its own": _tools(_nod(title="Nod")),
    "too many tools": _tools(*(_nod(name=f"t{i}") for i in range(21))),
    "a TURN username without its credential": _with(
        wire.IceIntent(servers=()), servers=[{"urls": ["turn:turn.example.org"], "username": "1:d"}]
    ),
    "a TURN server without credentials": _with(
        wire.IceIntent(servers=()), servers=[{"urls": ["stun:turn.example.org", "turns:turn.example.org:5349"]}]
    ),
    "a STUN server with credentials": _with(
        wire.IceIntent(servers=()), servers=[{"urls": ["stun:turn.example.org"], "username": "1:d", "credential": "c"}]
    ),
    "an ICE server without a URL": _with(wire.IceIntent(servers=()), servers=[{"urls": []}]),
    "an ICE server over HTTP": _with(wire.IceIntent(servers=()), servers=[{"urls": ["https://turn.example.org"]}]),
    "five ICE servers": _with(wire.IceIntent(servers=()), servers=[{"urls": ["stun:turn.example.org"]}] * 5),
    "a welcome with null ICE servers": _with(wire.Welcome(device_id="d", room="salon", capabilities=()), ice=None),
    "brand that is not a slug": _manifest(
        device={"id": "d", "model": "m", "room": "salon", "brand": "Pollen Robotics"}
    ),
}


@pytest.mark.parametrize("data", OFF_CONTRACT.values(), ids=OFF_CONTRACT.keys())
def test_off_contract_payloads_are_refused_by_the_code_and_by_the_schema(data: dict[str, Any]) -> None:
    with pytest.raises(ContractError):
        wire.decode(data)
    assert not validator(data["type"]).is_valid(data)


@pytest.mark.parametrize(
    "data",
    [
        {"type": "intent.dance", "id": "1", "at": "2026-10-30T12:00:00+00:00", "payload": {}},
        {"type": "ack", "id": "", "at": "2026-10-30T12:00:00+00:00", "payload": {"of": "x"}},
        {"type": "ack", "id": "1", "at": "yesterday", "payload": {"of": "x"}},
        {"type": "ack", "id": "1", "at": "2026-10-30T12:00:00+00:00", "payload": {"of": "x"}, "from": "me"},
        ["not", "an", "object"],
    ],
    ids=["unknown type", "empty id", "bad time", "extra envelope key", "not an object"],
)
def test_malformed_envelopes_are_refused(data: object) -> None:
    with pytest.raises(ContractError):
        wire.decode(data)


@pytest.mark.parametrize(
    "manifest",
    [
        {"protocol": "nestor.satellite/1", "device": {"id": "a", "model": "", "room": "salon"}},
        {"protocol": "nestor.satellite/1", "device": {"id": "a", "model": "m"}},
        {"protocol": "nestor.satellite/1", "device": {"id": "a", "model": "m", "room": "s"}, "capabilities": "all"},
        {
            "protocol": "nestor.satellite/1",
            "device": {"id": "a", "model": "m", "room": "s"},
            "capabilities": [{"name": "audio.capture"}, {"name": "audio.capture"}],
        },
    ],
    ids=["empty model", "no room", "capabilities not a list", "declared twice"],
)
def test_invalid_manifests_are_refused(manifest: dict[str, Any]) -> None:
    with pytest.raises(ContractError):
        Manifest.from_json(manifest)


def test_a_device_declares_tools_once_each_and_only_with_their_capability() -> None:
    Manifest.from_json(_tools(_nod(), _nod(name="shake_head"))["payload"]["manifest"])
    with pytest.raises(ContractError, match="twice"):
        Manifest.from_json(_tools(_nod(), _nod())["payload"]["manifest"])
    without = {**_tools(_nod())["payload"]["manifest"], "capabilities": []}
    with pytest.raises(ContractError, match=r"device\.tools"):
        Manifest.from_json(without)


def test_the_schema_refuses_a_tool_whose_parameters_are_not_a_json_schema() -> None:
    malformed = _tools(_nod(parameters={"type": "object", "properties": {"direction": {"type": "text"}}}))
    assert not validator("hello").is_valid(malformed)


def test_a_tool_s_parameters_are_bounded_where_no_schema_can_say_it() -> None:
    def described(size: int) -> dict[str, Any]:
        parameters = {"type": "object", "description": ""}
        parameters["description"] = "x" * (size - len(json.dumps(parameters, separators=(",", ":"))))
        return _tools(_nod(parameters=parameters))["payload"]["manifest"]

    Manifest.from_json(described(MAX_TOOL_PARAMETERS))
    with pytest.raises(ContractError, match="characters"):
        Manifest.from_json(described(MAX_TOOL_PARAMETERS + 1))


def test_a_message_schema_s_title_is_never_cut_mid_sentence() -> None:
    titles = {name: wire.schemas()[f"{name}.json"]["title"] for name in wire.Message.types()}
    assert {name: title for name, title in titles.items() if not title.endswith(".")} == {}


def test_the_committed_schemas_are_up_to_date() -> None:
    committed = {p.name: json.loads(p.read_text()) for p in wire.SCHEMAS.glob("*.json")}
    assert committed == wire.schemas(), "run `nestor satellites schemas` (wire.write_schemas()) and commit"


def test_a_message_type_is_defined_once() -> None:
    with pytest.raises(ContractError):

        class _Again(wire.Message, message_type="ack", direction=wire.Direction.TO_CORE):
            of: str


# Pairing bodies.


def test_a_pairing_request_with_its_enrollment_code_matches_its_schema() -> None:
    sent = {"manifest": MANIFEST.to_json(), "enrollment_code": "K7QF-2M9X", "method": "enrollment.qr"}
    validator("pairing.request").validate(sent)
    asked = wire.PairingRequest.from_json(sent)
    assert (asked.manifest, asked.enrollment_code, asked.method) == (MANIFEST, "K7QF-2M9X", PairingMethod.QR)
    assert wire.PairingRequest.from_json({"manifest": MANIFEST.to_json()}).enrollment_code is None


@pytest.mark.parametrize(
    "body",
    [
        {"manifest": MANIFEST.to_json(), "enrollment_code": "K7QF2M9X"},
        {"manifest": MANIFEST.to_json(), "method": "enrollment.qr"},
        {"manifest": MANIFEST.to_json(), "enrollment_code": "K7QF2M9X", "method": "device_code.display"},
        {"manifest": MANIFEST.to_json(), "enrollment_code": "", "method": "enrollment.qr"},
        {"manifest": MANIFEST.to_json(), "extra": 1},
        MANIFEST.to_json(),
    ],
    ids=["code alone", "method alone", "device code method", "empty code", "unknown key", "a bare manifest"],
)
def test_an_off_contract_pairing_request_is_refused(body: dict[str, Any]) -> None:
    assert not validator("pairing.request").is_valid(body)
    with pytest.raises(ContractError):
        wire.PairingRequest.from_json(body)


@pytest.mark.parametrize(
    "methods", [[], ["enrollment.provisioning", "enrollment.provisioning"], ["fax"], "enrollment.qr"]
)
def test_a_manifest_declares_its_pairing_methods_once_each(methods: Any) -> None:
    with pytest.raises(ContractError):
        Manifest.from_json(MANIFEST.to_json() | {"pairing_methods": methods})


def test_the_answers_match_their_schemas() -> None:
    from datetime import UTC, datetime

    at = datetime(2026, 10, 30, tzinfo=UTC)
    ticket = PairingTicket(id="p", status=PairingStatus.PENDING, expires_at=at, device_code="042917")
    validator("pairing.ticket").validate(wire.ticket_json(ticket))
    validator("pairing.state").validate(wire.state_json(PairingState(status=PairingStatus.PENDING, identify=True)))
    validator("pairing.error").validate(wire.error_json("enrollment_refused", "no", reason="used"))
    validator("pairing.error").validate(wire.error_json("too_many_attempts", "wait", retry_after_s=12.4))
    validator("pairing.enrollment").validate({"enrollment_code": "K7QF2M9X", "method": "enrollment.input"})
