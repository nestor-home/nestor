"""The satellite wire protocol `nestor.satellite/1`: JSON messages in one envelope, whatever the transport,
and the JSON bodies of pairing over HTTP. The standard is https://nestorhome.dev/docs/satellites/protocol/.

    {"type": "intent.expression", "id": "…", "at": "2026-10-30T12:00:00+00:00",
     "payload": {"expression": "joy", "intensity": 1.0}}

The link, a WebSocket per device, carries them; WebRTC only carries media: the voice's audio, and the sessions a
person opens to watch or call (`intent.media.open`). Satellite → core: `hello` (its manifest and token, first),
`ack` (of an intent id), `observation.*`, `input.text`, `update.status`, `media.snapshot`. Core → satellite:
`welcome` (what it may do), `intent.*` (`intent.text`, `intent.update`, `intent.media.*` included), each
acknowledged by id.

Pairing bodies (`PairingRequest`, `EnrollmentProof`, and the answers `ticket_json`, `state_json`,
`error_json`) are published as `pairing.*.json`.

The message classes are the source of truth: `schemas()` derives the JSON Schemas published for
drivers written in other languages, and `decode` enforces the same constraints.
"""

import dataclasses
import enum
import functools
import json
import re
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, ClassVar, Self, dataclass_transform, get_args, get_origin, get_type_hints

from nestor.core import Capability, ContractError, new_id, utc_now
from nestor.core.events import codec
from nestor.modules.behavior import Behavior, Expression
from nestor.modules.satellites.types import (
    AUDIO_CAPTURE,
    FORMAT_PATTERN,
    MAX_VARIANTS,
    MAX_WAKE_WORD,
    PERSON_DETECTION,
    PROTOCOL,
    SPEECH_ACTIVITY,
    TEXT_INPUT,
    TOOLS,
    UPDATE,
    VIDEO_CAPTURE,
    Attention,
    Manifest,
    Meaning,
    PairingMethod,
    PairingState,
    PairingStatus,
    PairingTicket,
    Proof,
    SleepReason,
    UpdateState,
    Wake,
    WakeEngine,
    WakeWord,
)

SCHEMAS = Path(__file__).parent / "schemas"
SCHEMA_BASE = "https://nestorhome.dev/schemas/satellite/1/"


@dataclass(frozen=True, slots=True)
class Bounds:
    """Inclusive limits of a number field, checked on decode and published in the schema."""

    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True, slots=True)
class Size:
    """Inclusive length limits of a text field, and the regular expression it must match when given,
    checked on decode and published in the schema."""

    minimum: int
    maximum: int
    pattern: str | None = None


@dataclass(frozen=True, slots=True)
class Items:
    """Inclusive limits on the number of items of an array field, and whether they must differ, checked on decode and
    published in the schema."""

    minimum: int
    maximum: int
    unique: bool = False


type Unit = Annotated[float, Bounds(0.0, 1.0)]
type Count = Annotated[int, Bounds(0)]
type Token = Annotated[str, Size(1, 128)]
type Typed = Annotated[str, Size(1, 4000)]  # what a person types in one go
SHOWN_MAX = 16000  # characters of one `intent.text`: a longer answer goes in several
type Shown = Annotated[str, Size(1, SHOWN_MAX)]  # one message of the assistant
type Version = Annotated[str, Size(1, 64)]  # a version of the software a device runs
type Link = Annotated[str, Size(9, 512, r"^https://\S+$")]  # an address for people, opened by their browser
type Session = Annotated[str, Size(1, 64)]  # a media session's id, given by the core
type Lasting = Annotated[int, Bounds(1, 3600)]  # the longest a media session may last, in seconds
SNAPSHOT_MAX = 4_000_000  # characters of a still picture in base64: about 3 MB of JPEG
type Jpeg = Annotated[str, Size(1, SNAPSHOT_MAX)]  # a JPEG picture, in base64
type Word = Annotated[str, Size(1, MAX_WAKE_WORD)]  # a wake word, or one of its variants
type Variants = Annotated[tuple[Word, ...], Items(0, MAX_VARIANTS, unique=True)]  # other spellings that wake it too
type Digest = Annotated[str, Size(64, 64, r"^[0-9a-f]{64}$")]  # a SHA-256, in lowercase hexadecimal
type Format = Annotated[str, Size(1, 64, FORMAT_PATTERN)]  # a model's format, named by its uploader
type Why = Annotated[str, Size(1, 500)]  # why something failed, in English, for whoever reads the logs
type CallId = Annotated[str, Size(1, 64)]  # a tool call's id, given by the core
type ToolName = Annotated[str, Size(1, 48, r"^[a-z][a-z0-9_]{0,47}$")]  # a tool's name, as the device declared it
type Arguments = Mapping[str, Any]  # a JSON object
TOOL_OUTPUT_MAX = 8000  # characters of what a device's tool tells the model
TOOL_WAIT_S = 10.0  # a device answers a tool call within this, or the call fails
type ToolOutput = Annotated[str, Size(0, TOOL_OUTPUT_MAX)]
type IceUrl = Annotated[str, Size(6, 512, r"^(stun|stuns|turn|turns):\S+$")]  # a STUN or TURN server, WebRTC-style
TURN_URL = "^turns?:"  # an `IceUrl` of a TURN server: it takes credentials
type IceSecret = Annotated[str, Size(1, 512)]  # a TURN username, or its credential
ESTABLISH_S = 15.0  # a WebRTC connection is up within this once its offer is answered, or its peers cannot reach


@dataclass(frozen=True, slots=True, kw_only=True)
class WakeModelFile:
    """A model trained for the household's word, in `format`: a device with an engine for that format fetches it
    (`GET /satellites/{device_id}/wake-model/{sha256}`, with its token), checks its size and SHA-256, keeps it by its
    digest."""

    format: Format
    sha256: Digest
    size: Annotated[int, Bounds(1)]  # bytes


@dataclass(frozen=True, kw_only=True)
class WakeSettings:
    """The household's wake word: its variants, its sensitivity (0 to 1, higher wakes more easily), and the model
    trained for it (absent when there is none: spot it as keywords). `welcome.wake` and `intent.wake_word` carry it."""

    word: Word
    variants: Variants
    sensitivity: Unit
    model: WakeModelFile | None = None

    @classmethod
    def of(cls, wake: WakeWord) -> Self:
        model = wake.model
        file = WakeModelFile(format=model.format, sha256=model.sha256, size=model.size) if model else None
        return cls(word=wake.word, variants=wake.variants, sensitivity=wake.sensitivity.level, model=file)


@dataclass(frozen=True, kw_only=True)
class IceServer:
    """A STUN or TURN server a WebRTC connection gathers its candidates with, as WebRTC's `RTCIceServer` names it: a
    TURN server (any `turn:` or `turns:` URL) with the `username` and `credential` the core made for this peer (R2), a
    STUN server without: a relay takes credentials, and a WebRTC stack refuses one without."""

    urls: Annotated[tuple[IceUrl, ...], Items(1, 8)]
    username: IceSecret | None = None
    credential: IceSecret | None = None
    rules: ClassVar[dict[str, Any]] = {
        "if": {"properties": {"urls": {"type": "array", "contains": {"type": "string", "pattern": TURN_URL}}}},
        "then": {"required": ["username", "credential"]},
        "else": {"properties": {"username": False, "credential": False}},
    }

    @property
    def relays(self) -> bool:
        """Whether it is a TURN server."""
        return any(re.match(TURN_URL, url) for url in self.urls)

    def __post_init__(self) -> None:
        if (self.username is not None, self.credential is not None) != (self.relays, self.relays):
            raise ContractError("a TURN server has a username and a credential, a STUN server neither")


type IceList = Annotated[tuple[IceServer, ...], Items(0, 4)]  # the servers a peer gathers with


class Direction(StrEnum):
    TO_CORE = "to_core"
    TO_SATELLITE = "to_satellite"


@dataclass_transform(frozen_default=True, kw_only_default=True)
@dataclass(frozen=True, kw_only=True)
class Message:
    message_type: ClassVar[str] = ""
    direction: ClassVar[Direction]
    rules: ClassVar[dict[str, Any]] = {}  # the payload schema's rules across fields (`__post_init__` checks)
    _registry: ClassVar[dict[str, type["Message"]]] = {}

    def __init_subclass__(cls, *, message_type: str, direction: Direction, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if message_type in Message._registry:
            raise ContractError(f"message type {message_type!r} is defined twice")
        cls.message_type, cls.direction = message_type, direction
        dataclass(frozen=True, kw_only=True)(cls)
        Message._registry[message_type] = cls

    @staticmethod
    def types() -> dict[str, type["Message"]]:
        return dict(Message._registry)


class Hello(Message, message_type="hello", direction=Direction.TO_CORE):
    """First message of a link: the device's manifest (its id must be the paired one) and its token."""

    manifest: Manifest
    token: Token


class Ack(Message, message_type="ack", direction=Direction.TO_CORE):
    """The intent `of` was received (carrying it out is the device's business)."""

    of: str


class PersonObservation(Message, message_type="observation.person.detected", direction=Direction.TO_CORE):
    """People seen by the device's own detector, now (no image leaves the device)."""

    count: Count
    confidence: Unit


class SpeechActivityObservation(Message, message_type="observation.speech.activity", direction=Direction.TO_CORE):
    """Voice activity detected on the device started (`active`) or stopped."""

    active: bool


class WakeObservation(Message, message_type="observation.wake", direction=Direction.TO_CORE):
    """The device woke: its microphone goes to the core from the end of its word, at once, until `intent.sleep`
    (W2-W4). `word` and its `score` with `by: word` only; `by: listen` confirms it took `intent.listen` (W5)."""

    by: Wake
    word: Word | None = None
    score: Unit | None = None
    rules: ClassVar[dict[str, Any]] = {
        "if": {"properties": {"by": {"const": Wake.WORD.value}}},
        "then": {"required": ["word", "score"]},
        "else": {"properties": {"word": False, "score": False}},
    }

    def __post_init__(self) -> None:
        heard = self.by is Wake.WORD
        if (self.word is not None, self.score is not None) != (heard, heard):
            raise ContractError("observation.wake: a word and its score go with `by: word`, and only with it")


class WakeCancelled(Message, message_type="observation.wake.cancelled", direction=Direction.TO_CORE):
    """The person cut the device's listening on the device (a button, the microphone switched off): it sleeps (W4)."""


class WakeWordObservation(Message, message_type="observation.wake_word", direction=Direction.TO_CORE):
    """How the device listens for the household's word, once it applied a `welcome.wake` or an `intent.wake_word`
    (W7): with the model, as keywords, or not at all (`none`: it wakes by a person's action only); `error` says why the
    model could not be used (fetched, verified or loaded)."""

    word: Word
    engine: WakeEngine
    error: Why | None = None


class TextInput(Message, message_type="input.text", direction=Direction.TO_CORE):
    """What a person typed on the device: a turn of its room's conversation (needs `text.input`)."""

    text: Typed


class UpdateStatusReport(Message, message_type="update.status", direction=Direction.TO_CORE):
    """Where the device's own software stands, as found at its own source (needs `device.update`)."""

    state: UpdateState
    version: Version | None = None  # the newer version; required for every state but `current`
    notes: Link | None = None  # what that version changes, found at the same source; never fetched by the core
    rules: ClassVar[dict[str, Any]] = {
        "if": {"properties": {"state": {"const": UpdateState.CURRENT.value}}},
        "then": {"properties": {"version": False, "notes": False}},
        "else": {"required": ["version"]},
    }

    def __post_init__(self) -> None:
        current = self.state == UpdateState.CURRENT
        if (self.version is None) != current or (current and self.notes is not None):
            raise ContractError("update.status: a version, and its notes, go with every state but current")


class Welcome(Message, message_type="welcome", direction=Direction.TO_SATELLITE):
    """Answer to `hello`: where the device is and what it was allowed to do; `voice`: the core talks with it, so a
    device allowed audio offers its voice (A1); without, its audio serves only the calls a person opens (M1)."""

    device_id: str
    room: str
    capabilities: tuple[str, ...]
    voice: bool = True
    wake: WakeSettings | None = None  # the household's wake word, to a device allowed `audio.capture` (W7)
    ice: IceList | None = None  # what its WebRTC connections gather with (R1); absent when the core has none


class BehaviorIntent(Message, message_type="intent.behavior", direction=Direction.TO_SATELLITE):
    """The assistant's attitude changed: show it until the next one."""

    behavior: Behavior


class ExpressionIntent(Message, message_type="intent.expression", direction=Direction.TO_SATELLITE):
    """An expression, sent as the matching audio is played (a laugh when the laugh is heard)."""

    expression: Expression
    intensity: Unit = 1.0


class BeatIntent(Message, message_type="intent.beat", direction=Direction.TO_SATELLITE):
    """A word is being played: a light speech accent."""


class IdentifyIntent(Message, message_type="intent.identify", direction=Direction.TO_SATELLITE):
    """A person asks the device to make itself noticed for a few seconds (blink, wiggle, chime)."""


class TextIntent(Message, message_type="intent.text", direction=Direction.TO_SATELLITE):
    """The assistant's words, to show (needs `text.display`); `final` on the last message of a turn."""

    text: Shown
    final: bool = True


class UpdateIntent(Message, message_type="intent.update", direction=Direction.TO_SATELLITE):
    """A person asks the device to install `version`, the newer one it reported, and start again on it."""

    version: Version


class WakeWordIntent(WakeSettings, Message, message_type="intent.wake_word", direction=Direction.TO_SATELLITE):
    """The household's wake word changed: listen for it as given from now on, and say how (W7).
    The word and its variants at that sensitivity, with `model` when one was trained for it; the device answers with
    `observation.wake_word`."""


class ListenIntent(Message, message_type="intent.listen", direction=Direction.TO_SATELLITE):
    """Wake to hear the answer to what the core just said, and confirm it with `observation.wake {by: listen}`.
    Only when the core's voice ended playing in the last 3 s; otherwise acknowledged and ignored (W5)."""


class SleepIntent(Message, message_type="intent.sleep", direction=Direction.TO_SATELLITE):
    """Sleep: send only silence again until the next wake (W1, W4). `ended`: the conversation was closed; `no_speech`:
    nothing was said to the assistant within the listening window; `done`: a quick action was done at a glance and
    nothing more is expected, right after the turn's `intent.acknowledge {done}` (finish showing it, then sleep)."""

    reason: SleepReason


class AttentionIntent(Message, message_type="intent.attention", direction=Direction.TO_SATELLITE):
    """How far to turn to the person since the wake (W8). Every wake starts at `glance`: a light, quick sign, woken
    for one request and ready to sleep again. `conversation`, sent at most once per wake when the exchange goes on (the
    first answer asks the person something, or a second request is answered): full attention, head up and following
    the person, until the device sleeps. Sent only to a device allowed `audio.capture`."""

    attention: Attention


class AcknowledgeIntent(Message, message_type="intent.acknowledge", direction=Direction.TO_SATELLITE):
    """Show what `meaning` says of the turn, briefly and never with speech: `heard`, it was heard and the assistant is
    at work on it (a thinking cue; again when its first words are slow); `done`, a quick action was done and nothing
    is said of it (a nod, a short chime); `failed`, the assistant could not answer (a short error tone, a shake of the
    head). Sent only to a device allowed `device.acknowledge`."""

    meaning: Meaning


class IceIntent(Message, message_type="intent.ice", direction=Direction.TO_SATELLITE):
    """The ICE servers to use from now on: every new WebRTC connection takes the last ones received; a connection
    already up keeps its own, but the voice is made again with them as soon as the device is asleep and nothing engages
    it, never during a conversation (R1). Sent when they change, and halfway through their credentials' life."""

    servers: IceList


class MediaOpenIntent(Message, message_type="intent.media.open", direction=Direction.TO_SATELLITE):
    """A person opened a session: offer it at once (`POST /satellites/{device_id}/media`), the camera's video when
    `video`, the microphone and the speaker both ways when `audio` (a call); show it while it lasts, end it at
    `max_s` at the latest (M1 to M3)."""

    session: Session
    video: bool
    audio: bool
    max_s: Lasting


class MediaCloseIntent(Message, message_type="intent.media.close", direction=Direction.TO_SATELLITE):
    """End the session `session` now (M2)."""

    session: Session


class SnapshotIntent(Message, message_type="intent.media.snapshot", direction=Direction.TO_SATELLITE):
    """Take a still picture now and send it (`media.snapshot`); needs `video.capture`."""


class SnapshotReport(Message, message_type="media.snapshot", direction=Direction.TO_CORE):
    """The still picture asked by the intent `of`: a JPEG, in base64 (needs `video.capture`)."""

    of: str
    jpeg: Jpeg


class ToolCallIntent(Message, message_type="intent.tool.call", direction=Direction.TO_SATELLITE):
    """The model calls one of the device's tools, `name` as the manifest declares it (needs `device.tools`).

    Run it with `arguments` and answer `observation.tool.result` with the same `call_id` within `TOOL_WAIT_S`."""

    call_id: CallId
    name: ToolName
    arguments: Arguments


class ToolResult(Message, message_type="observation.tool.result", direction=Direction.TO_CORE):
    """What the call `call_id` gave: its `output` for the model, or the `error` it failed with, never both (needs
    `device.tools`)."""

    call_id: CallId
    output: ToolOutput | None = None
    error: Why | None = None
    rules: ClassVar[dict[str, Any]] = {"oneOf": [{"required": ["output"]}, {"required": ["error"]}]}

    def __post_init__(self) -> None:
        if (self.output is None) == (self.error is None):
            raise ContractError("observation.tool.result: an output or an error, exactly one")


# What a satellite must have been allowed before it sends a message of that kind, or the core sends it one.
NEEDS: dict[type[Message], Capability] = {
    WakeObservation: AUDIO_CAPTURE,
    WakeCancelled: AUDIO_CAPTURE,
    WakeWordObservation: AUDIO_CAPTURE,
    WakeWordIntent: AUDIO_CAPTURE,
    ListenIntent: AUDIO_CAPTURE,
    SleepIntent: AUDIO_CAPTURE,
    PersonObservation: PERSON_DETECTION,
    SpeechActivityObservation: SPEECH_ACTIVITY,
    TextInput: TEXT_INPUT,
    UpdateStatusReport: UPDATE,
    SnapshotReport: VIDEO_CAPTURE,
    ToolCallIntent: TOOLS,
    ToolResult: TOOLS,
}


# Pairing over HTTP.

ERRORS = {  # what each error answer means, by code, with its HTTP status
    "invalid_request": 422,  # the body does not follow its schema
    "protocol_unsupported": 422,  # the manifest names another version of the protocol
    "too_many_pending": 429,  # too many devices wait for a proof: retry later
    "too_many_attempts": 429,  # too many wrong enrollment codes: retry after `retry_after_s`
    "enrollment_refused": 403,  # the enrollment code pairs nothing: `reason` says why
    "not_pending": 409,  # the pairing no longer waits for a proof (the other proof won, or it expired)
}
REFUSALS = ("unknown", "expired", "used", "cancelled")


@dataclass(frozen=True, slots=True)
class PairingRequest:
    """`POST /satellites/pairings`: a device asks to pair, with its enrollment code if it has one."""

    manifest: Manifest
    enrollment_code: str | None = None
    method: PairingMethod | None = None  # how it received the code; required with it

    @classmethod
    def from_json(cls, data: object) -> "PairingRequest":
        if (
            not isinstance(data, dict)
            or "manifest" not in data
            or set(data) - {"manifest", "enrollment_code", "method"}
        ):
            raise ContractError(
                "a pairing request is an object with a manifest, and an enrollment_code with its method"
            )
        manifest = Manifest.from_json(data["manifest"])
        if ("enrollment_code" in data) != ("method" in data):
            raise ContractError("enrollment_code and method come together")
        if "enrollment_code" not in data:
            return cls(manifest)
        proof = EnrollmentProof.from_json({"enrollment_code": data["enrollment_code"], "method": data["method"]})
        return cls(manifest, proof.enrollment_code, proof.method)


@dataclass(frozen=True, slots=True)
class EnrollmentProof:
    """`POST /satellites/pairings/{pairing_id}/enrollment`: the enrollment code a pending device got."""

    enrollment_code: str
    method: PairingMethod

    @classmethod
    def from_json(cls, data: object) -> "EnrollmentProof":
        if not isinstance(data, dict) or set(data) != {"enrollment_code", "method"}:
            raise ContractError("an enrollment proof is an object with exactly enrollment_code and method")
        code, method = data["enrollment_code"], data["method"]
        if not isinstance(code, str) or not 0 < len(code) <= 32:
            raise ContractError("enrollment_code must be a string of 1 to 32 characters")
        if method not in {m.value for m in PairingMethod if m.proof is Proof.ENROLLMENT_CODE}:
            raise ContractError(f"method {method!r} is not an enrollment method")
        return cls(code, PairingMethod(method))


def ticket_json(ticket: PairingTicket) -> dict[str, Any]:
    answer = {"pairing_id": ticket.id, "status": ticket.status.value, "expires_at": ticket.expires_at.isoformat()}
    return answer | ({"device_code": ticket.device_code} if ticket.device_code is not None else {})


def state_json(state: PairingState) -> dict[str, Any]:
    answer: dict[str, Any] = {"status": state.status.value}
    if state.token is not None:
        answer["token"] = state.token
    if state.satellite is not None:
        answer |= {
            "device_id": state.satellite.id,
            "room": state.satellite.room,
            "capabilities": sorted(state.satellite.capabilities),
        }
    if state.identify:
        answer["identify"] = True
    return answer


def error_json(
    code: str, detail: str, *, reason: str | None = None, retry_after_s: float | None = None
) -> dict[str, Any]:
    answer: dict[str, Any] = {"error": code, "detail": detail}
    if reason is not None:
        answer["reason"] = reason
    if retry_after_s is not None:
        answer["retry_after_s"] = round(retry_after_s)
    return answer


def _pairing_schemas() -> dict[str, dict[str, Any]]:
    enrollment_methods = [m.value for m in PairingMethod if m.proof is Proof.ENROLLMENT_CODE]
    code = {"type": "string", "minLength": 1, "maxLength": 32}
    status = {"enum": [s.value for s in PairingStatus]}
    at = {"type": "string", "format": "date-time"}
    bodies: dict[str, tuple[str, dict[str, Any]]] = {
        "pairing.request.json": ("POST /satellites/pairings: a device asks to pair", {
            "properties": {"manifest": {"$ref": "manifest.json"}, "enrollment_code": code,
                           "method": {"enum": enrollment_methods}},
            "required": ["manifest"],
            "dependentRequired": {"enrollment_code": ["method"], "method": ["enrollment_code"]},
        }),
        "pairing.enrollment.json": ("POST /satellites/pairings/{pairing_id}/enrollment: a pending device's code", {
            "properties": {"enrollment_code": code, "method": {"enum": enrollment_methods}},
            "required": ["enrollment_code", "method"],
        }),
        "pairing.ticket.json": ("201 answer to a pairing request", {
            "properties": {"pairing_id": {"type": "string", "minLength": 1}, "status": status, "expires_at": at,
                           "device_code": {"type": "string", "pattern": "^[0-9]{6}$"}},
            "required": ["pairing_id", "status", "expires_at"],
        }),
        "pairing.state.json": ("GET /satellites/pairings/{pairing_id}: where a pairing stands", {
            "properties": {"status": status, "token": {"type": "string", "minLength": 1},
                           "device_id": {"type": "string"}, "room": {"type": "string"},
                           "capabilities": {"type": "array", "items": {"type": "string"}},
                           "identify": {"const": True}},
            "required": ["status"],
        }),
        "pairing.error.json": ("Error answer of the pairing endpoints", {
            "properties": {"error": {"enum": list(ERRORS)}, "detail": {"type": "string"},
                           "reason": {"enum": list(REFUSALS)}, "retry_after_s": {"type": "integer", "minimum": 0}},
            "required": ["error", "detail"],
        }),
    }  # fmt: skip
    return {
        name: {**_header(name, title), "type": "object", **body, "additionalProperties": False}
        for name, (title, body) in bodies.items()
    }


@dataclass(frozen=True, slots=True)
class Envelope:
    message: Message
    id: str
    at: datetime


def encode(message: Message, *, id: str | None = None, at: datetime | None = None) -> dict[str, Any]:
    payload = _encode_object(message)
    return {"type": message.message_type, "id": id or new_id(), "at": (at or utc_now()).isoformat(), "payload": payload}


def decode(data: object) -> Envelope:
    """Validate and decode a received message; anything off-contract is a `ContractError`."""
    if not isinstance(data, dict) or set(data) != {"type", "id", "at", "payload"}:
        raise ContractError("a message is an object with exactly type, id, at and payload")
    cls = Message._registry.get(data["type"]) if isinstance(data["type"], str) else None
    if cls is None:
        raise ContractError(f"unknown message type {data['type']!r}")
    if not isinstance(data["id"], str) or not 0 < len(data["id"]) <= 64:
        raise ContractError("message id must be a non-empty string of at most 64 characters")
    try:
        at = datetime.fromisoformat(data["at"])
    except (TypeError, ValueError):
        raise ContractError(f"message time {data['at']!r} is not an ISO 8601 date-time") from None
    return Envelope(_decode_object(data["payload"], cls, cls.message_type), data["id"], at)


def write_schemas(folder: Path = SCHEMAS) -> list[Path]:
    """Regenerate the published schemas (`nestor satellites schemas`); returns the files written."""
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name, schema in schemas().items():
        path = folder / name
        path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n")
        written.append(path)
    return written


def schemas() -> dict[str, dict[str, Any]]:
    """The published JSON Schemas, by file name: one per message type, the manifest, and the pairing bodies."""
    found = {"manifest.json": {**_header("manifest.json", "Satellite manifest"), **Manifest.json_schema()}}
    found |= _pairing_schemas()
    for message_type, cls in sorted(Message._registry.items()):
        name = f"{message_type}.json"
        found[name] = {
            **_header(name, _title(cls)),
            "x-direction": cls.direction.value,
            "type": "object",
            "properties": {
                "type": {"const": message_type},
                "id": {"type": "string", "minLength": 1, "maxLength": 64},
                "at": {"type": "string", "format": "date-time"},
                "payload": _object_schema(cls),
            },
            "required": ["type", "id", "at", "payload"],
            "additionalProperties": False,
        }
    return found


def _title(cls: type["Message"]) -> str:
    """A message's title: the first paragraph of its docstring, on one line."""
    return " ".join((cls.__doc__ or cls.message_type).strip().split("\n\n")[0].split())


def _header(name: str, title: str) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_BASE + name,
        "title": title,
        "x-protocol": PROTOCOL,
    }


def _required(field: dataclasses.Field[Any]) -> bool:
    return field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING


@functools.cache
def _shape(cls: type) -> tuple[tuple[dataclasses.Field[Any], ...], dict[str, Any]]:
    """A dataclass's fields and their type hints, read once per class."""
    return dataclasses.fields(cls), get_type_hints(cls, include_extras=True)  # ty: ignore[invalid-argument-type]


def _encode_object(value: object) -> dict[str, Any]:
    """Its fields, those unset (`None`) absent, never null."""
    fields, _ = _shape(type(value))
    return {f.name: _encode(item) for f in fields if (item := getattr(value, f.name)) is not None}


def _encode(value: object) -> Any:
    if isinstance(value, Manifest):
        return value.to_json()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _encode_object(value)
    if isinstance(value, tuple):  # items encoded alike: an object's unset fields absent
        return [_encode(item) for item in value]
    return codec.encode(value)


def _decode_object(value: object, cls: Any, where: str) -> Any:
    fields, hints = _shape(cls)
    names = {f.name for f in fields}
    if not isinstance(value, dict) or set(value) - names:
        raise ContractError(f"{where}: unexpected payload {value!r}")
    missing = [f.name for f in fields if f.name not in value and _required(f)]
    if missing:
        raise ContractError(f"{where}: missing {', '.join(missing)}")
    return cls(**{name: _decode(item, hints[name], f"{where}.{name}") for name, item in value.items()})


def _object_schema(cls: Any) -> dict[str, Any]:
    """An object's schema: its fields, and its rules across them (`rules`, which its `__post_init__` checks)."""
    fields, hints = _shape(cls)
    return {
        "type": "object",
        "properties": {f.name: _schema(hints[f.name]) for f in fields},
        "required": [f.name for f in fields if _required(f)],
        "additionalProperties": False,
        **getattr(cls, "rules", {}),
    }


def _optional(hint: Any) -> Any:
    """The type inside `X | None`, or `None` when the hint is not optional."""
    if isinstance(hint, types.UnionType) and type(None) in get_args(hint):
        (inner,) = (a for a in get_args(hint) if a is not type(None))
        return inner
    return None


def _unwrap(hint: Any) -> tuple[Any, Bounds | Size | Items | None]:
    if isinstance(hint, typing.TypeAliasType):
        hint = hint.__value__
    if get_origin(hint) is Annotated:
        base, *extras = get_args(hint)
        return base, next((e for e in extras if isinstance(e, Bounds | Size | Items)), None)
    return hint, None


def _decode(value: object, hint: Any, where: str) -> Any:
    if (inner := _optional(hint)) is not None:  # absent when unset, never null
        return _decode(value, inner, where)
    base, bounds = _unwrap(hint)
    if base is Manifest:
        return Manifest.from_json(value)
    if dataclasses.is_dataclass(base) and isinstance(base, type):
        return _decode_object(value, base, where)
    if get_origin(base) is tuple:
        return _decode_items(value, get_args(base)[0], bounds if isinstance(bounds, Items) else None, where)
    if base in (int, float) and (isinstance(value, bool) or not isinstance(value, int | float)):
        raise ContractError(f"{where}: expected a number, got {value!r}")
    if base is int and not isinstance(value, int):
        raise ContractError(f"{where}: expected an integer, got {value!r}")
    try:
        decoded = codec.decode(value, base)  # ty: ignore[invalid-argument-type]
    except ContractError as error:
        raise ContractError(f"{where}: {error}") from None
    if isinstance(bounds, Size) and not bounds.minimum <= len(decoded) <= bounds.maximum:
        raise ContractError(f"{where}: {len(decoded)} characters, expected {bounds.minimum} to {bounds.maximum}")
    if isinstance(bounds, Size) and bounds.pattern and not re.match(bounds.pattern, decoded):
        raise ContractError(f"{where}: {decoded!r} does not match {bounds.pattern}")
    if isinstance(bounds, Bounds) and (
        (bounds.minimum is not None and decoded < bounds.minimum)
        or (bounds.maximum is not None and decoded > bounds.maximum)
    ):
        raise ContractError(f"{where}: {decoded!r} is outside [{bounds.minimum}, {bounds.maximum}]")
    return decoded


def _decode_items(value: object, item: Any, bounds: Items | None, where: str) -> tuple[Any, ...]:
    if not isinstance(value, list):
        raise ContractError(f"{where}: expected an array, got {value!r}")
    items = tuple(_decode(v, item, f"{where}[{i}]") for i, v in enumerate(value))
    if bounds is not None and not bounds.minimum <= len(items) <= bounds.maximum:
        raise ContractError(f"{where}: {len(items)} items, expected {bounds.minimum} to {bounds.maximum}")
    if bounds is not None and bounds.unique and len(set(items)) != len(items):
        raise ContractError(f"{where}: items repeat")
    return items


def _schema(hint: Any) -> dict[str, Any]:
    if (inner := _optional(hint)) is not None:
        return _schema(inner)  # optional: absent rather than null
    base, bounds = _unwrap(hint)
    if base is Manifest:
        return {"$ref": "manifest.json"}
    if dataclasses.is_dataclass(base) and isinstance(base, type):
        return _object_schema(base)
    if get_origin(base) in (dict, Mapping):
        return {"type": "object"}
    if get_origin(base) is tuple:
        array: dict[str, Any] = {"type": "array", "items": _schema(get_args(base)[0])}
        if isinstance(bounds, Items):
            array |= {"minItems": bounds.minimum, "maxItems": bounds.maximum}
            if bounds.unique:
                array["uniqueItems"] = True
        return array
    if isinstance(base, type) and issubclass(base, enum.Enum):
        return {"enum": [m.value for m in base]}
    schema: dict[str, Any] = {str: {"type": "string"}, bool: {"type": "boolean"}, int: {"type": "integer"},
                              float: {"type": "number"}}[base]  # fmt: skip
    if isinstance(bounds, Size):
        schema |= {"minLength": bounds.minimum, "maxLength": bounds.maximum}
        if bounds.pattern:
            schema["pattern"] = bounds.pattern
    elif bounds is not None:
        schema |= {k: v for k, v in (("minimum", bounds.minimum), ("maximum", bounds.maximum)) if v is not None}
    return schema
