"""Satellites: devices that pair with the core, declare what they can do, observe and act.

A satellite never holds a second brain: it streams audio, reports observations made on the device
and carries out the intents the core sends it. Its manifest is the only thing it claims about
itself, again each time it connects; a household member only decides what to withhold from it.
"""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Any

from nestor.core import Capability, ContractError, Day, PersonId, folded
from nestor.modules.behavior import EXPRESSION, HEAD_MOTION
from nestor.modules.home import Presence

PROTOCOL = "nestor.satellite/1"  # the version this core's messages follow
# Every version this core accepts from devices: a later core may serve a device one version behind
# with one codec per version, translating to the same events (only one version exists yet).
PROTOCOLS = frozenset({PROTOCOL})
_PROTOCOL = re.compile(r"^nestor\.satellite/\d+$")

TEXT_INPUT = Capability("text.input")  # it sends what a person typed
TEXT_DISPLAY = Capability("text.display")  # it shows the assistant's words
AUDIO_CAPTURE = Capability("audio.capture")
AUDIO_PLAYBACK = Capability("audio.playback")
AUDIO = frozenset({AUDIO_CAPTURE, AUDIO_PLAYBACK})  # either one: the device exchanges audio over WebRTC
PERSON_DETECTION = Capability("vision.person_detection")
SPEECH_ACTIVITY = Capability("audio.speech_activity")
# it shows the signals of a turn without a word (`intent.acknowledge`): a thinking sound, a chime, an error tone
ACKNOWLEDGE = Capability("device.acknowledge")
IDENTIFY = Capability("device.identify")  # it can make itself noticed (blink, wiggle, chime): an aid, never a proof
UPDATE = Capability("device.update")  # it can install a newer version of its own software, on a person's request
VIDEO_CAPTURE = Capability("video.capture")  # it films, only in a session a person opened (`intent.media.open`)
MEDIA_INDICATOR = Capability("media.indicator")  # it shows that a session is open (a light, a screen)
# it offers the model tools of its own (`Manifest.tools`): a gesture, a sensor
TOOLS = Capability("device.tools")
# every capability the core gives a meaning to; a device may declare others
KNOWN = AUDIO | {
    TEXT_INPUT, TEXT_DISPLAY, PERSON_DETECTION, SPEECH_ACTIVITY, ACKNOWLEDGE, IDENTIFY, UPDATE, VIDEO_CAPTURE,
    MEDIA_INDICATOR, TOOLS, EXPRESSION, HEAD_MOTION,
}  # fmt: skip
UNASKED = frozenset({ACKNOWLEDGE, TOOLS, MEDIA_INDICATOR})  # opens nothing to anyone: nobody is asked to withhold it
WEBRTC = AUDIO | {VIDEO_CAPTURE}  # what a device opens WebRTC connections for: it gathers with the core's servers (R1)

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")  # device ids and rooms end up in addresses (`satellites:salon`)
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
MAX_CAPABILITIES = 32
MAX_NAME = 64
MAX_TOOLS = 20  # tools one device offers
MAX_TOOL_DESCRIPTION = 500  # characters
MAX_TOOL_PARAMETERS = 4000  # characters of a tool's parameters, as compact JSON: every turn of its room carries them
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


def check_room(room: str) -> str:
    if not _SLUG.match(room):
        raise ContractError(f"room {room!r} must be a lowercase slug (a-z, 0-9, - and _)")
    return room


def check_withheld(names: Iterable[str], declared: Iterable[Capability]) -> frozenset[Capability]:
    """What a person withholds: capabilities the core knows, or that a device they may mean `declared`. A misspelt one
    is refused, or the device would keep what they meant to withhold."""
    withheld = frozenset(Capability(n) for n in names)
    if unknown := withheld - KNOWN - frozenset(declared):
        raise ContractError(f"unknown capabilities to withhold: {', '.join(sorted(unknown))}")
    return withheld


MAX_SOFTWARE = 64


class ProtocolUnsupported(ContractError):
    """The device speaks another version of the satellite protocol: it must be updated."""


class Proof(StrEnum):
    """Which way the pairing proof travelled."""

    DEVICE_CODE = "device_code"  # the device presented a code, a person typed it in the admin
    ENROLLMENT_CODE = "enrollment_code"  # a person made a code in the admin and gave it to the device


class PairingMethod(StrEnum):
    """How a person can pair this device; it declares those it supports, the person picks one."""

    DISPLAY = "device_code.display"  # it shows its device code on a screen
    SPEECH = "device_code.speech"  # it says its device code aloud
    INPUT = "enrollment.input"  # an enrollment code can be typed on it
    PROVISIONING = "enrollment.provisioning"  # an enrollment code or URI can be set in its configuration
    QR = "enrollment.qr"  # it scans the QR code of a pairing URI

    @property
    def proof(self) -> Proof:
        return Proof.DEVICE_CODE if self.value.startswith("device_code.") else Proof.ENROLLMENT_CODE


# The order the admin recommends them in: what asks the least of the person first.
RECOMMENDED = (
    PairingMethod.DISPLAY,
    PairingMethod.SPEECH,
    PairingMethod.QR,
    PairingMethod.INPUT,
    PairingMethod.PROVISIONING,
)


def recommended(methods: "frozenset[PairingMethod] | tuple[PairingMethod, ...]") -> PairingMethod:
    """The method to highlight among those a device supports (all of them for an unknown device)."""
    return next((m for m in RECOMMENDED if m in methods), PairingMethod.PROVISIONING)


@dataclass(frozen=True, slots=True)
class Device:
    id: str
    model: str
    room: str
    brand: str | None = None  # its maker, as a slug ("pollen-robotics"); optional

    @classmethod
    def from_json(cls, data: object) -> "Device":
        if not isinstance(data, dict) or not {"id", "model", "room"} <= set(data) <= {"id", "model", "room", "brand"}:
            raise ContractError("device must have id, model and room, and may have a brand")
        for name in ("id", "room"):
            if not isinstance(data[name], str) or not _SLUG.match(data[name]):
                raise ContractError(f"device {name} {data[name]!r} must be a lowercase slug (a-z, 0-9, - and _)")
        if not isinstance(data["model"], str) or not 0 < len(data["model"]) <= 64:
            raise ContractError("device model must be a non-empty string of at most 64 characters")
        brand = data.get("brand")
        if brand is not None and (not isinstance(brand, str) or not _SLUG.match(brand)):
            raise ContractError(f"device brand {brand!r} must be a lowercase slug (a-z, 0-9, - and _)")
        return cls(data["id"], data["model"], data["room"], brand)

    @staticmethod
    def json_schema() -> dict[str, Any]:
        slug = {"type": "string", "pattern": _SLUG.pattern}
        return {
            "type": "object",
            "properties": {
                "id": slug,
                "model": {"type": "string", "minLength": 1, "maxLength": 64},
                "room": slug,
                "brand": slug,
            },
            "required": ["id", "model", "room"],
            "additionalProperties": False,
        }


@dataclass(frozen=True, slots=True)
class Software:
    """The software a device runs, as its package is named where it is installed from: `nestor-reachy`
    `0.4.0`. A device that updates itself installs newer versions of this package."""

    name: str
    version: str

    @classmethod
    def from_json(cls, data: object) -> "Software":
        if not isinstance(data, dict) or set(data) != {"name", "version"}:
            raise ContractError("software must have exactly a name and a version")
        for key in ("name", "version"):
            if not isinstance(data[key], str) or not 0 < len(data[key]) <= MAX_SOFTWARE:
                raise ContractError(f"software {key} must be a non-empty string of at most {MAX_SOFTWARE} characters")
        return cls(data["name"], data["version"])

    @staticmethod
    def json_schema() -> dict[str, Any]:
        text = {"type": "string", "minLength": 1, "maxLength": MAX_SOFTWARE}
        return {
            "type": "object",
            "properties": {"name": text, "version": text},
            "required": ["name", "version"],
            "additionalProperties": False,
        }


class ToolRisk(StrEnum):
    """What a device's tool does, as it declares it: the model is told, the toolbox treats it as any tool's risk."""

    READ = "read"  # observes only (a temperature, what a sensor measures)
    WRITE = "write"  # changes something (a gesture, a light on the device)


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceTool:
    """A tool a device offers the model (it declares `device.tools`): run on the device when the model calls it
    (`intent.tool.call`), its result told back (`observation.tool.result`). `parameters` is the JSON Schema of an
    object, what the model fills as the call's arguments, at most `MAX_TOOL_PARAMETERS` characters (the link checks it
    against the JSON Schema meta-schema: a model provider refuses a request with a malformed tool)."""

    name: str
    description: str
    parameters: Mapping[str, Any]
    risk: ToolRisk

    @classmethod
    def from_json(cls, data: object) -> "DeviceTool":
        if not isinstance(data, dict) or set(data) != {"name", "description", "parameters", "risk"}:
            raise ContractError("a tool has exactly a name, a description, parameters and a risk")
        name, description, parameters, risk = data["name"], data["description"], data["parameters"], data["risk"]
        if not isinstance(name, str) or not _TOOL_NAME.match(name):
            raise ContractError(f"tool name {name!r} must match {_TOOL_NAME.pattern}")
        if not isinstance(description, str) or not 0 < len(description) <= MAX_TOOL_DESCRIPTION:
            raise ContractError(f"tool {name}: a description of 1 to {MAX_TOOL_DESCRIPTION} characters")
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise ContractError(f"tool {name}: parameters are the JSON Schema of an object")
        if len(json.dumps(parameters, separators=(",", ":"))) > MAX_TOOL_PARAMETERS:
            raise ContractError(f"tool {name}: parameters of at most {MAX_TOOL_PARAMETERS} characters")
        if risk not in {r.value for r in ToolRisk}:
            raise ContractError(f"tool {name}: risk {risk!r} is read or write")
        return cls(name=name, description=description, parameters=parameters, risk=ToolRisk(risk))

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "parameters": dict(self.parameters),
                "risk": self.risk.value}  # fmt: skip

    def described(self, device: str) -> str:
        """Its description for the model, with the device that runs it, by name: a room may have several."""
        return f"{self.description} (runs on {device})"

    @staticmethod
    def json_schema() -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "name": {"type": "string", "pattern": _TOOL_NAME.pattern},
                "description": {"type": "string", "minLength": 1, "maxLength": MAX_TOOL_DESCRIPTION},
                "parameters": {
                    "$ref": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "properties": {"type": {"const": "object"}},
                    "required": ["type"],
                },
                "risk": {"enum": [r.value for r in ToolRisk]},
            },
            "required": ["name", "description", "parameters", "risk"],
            "additionalProperties": False,
        }


@dataclass(frozen=True, slots=True)
class DeclaredCapability:
    """A capability the device claims, with its own parameters (`{"name": "audio.capture", "formats": [...]}`)."""

    name: Capability
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Manifest:
    """What a device says about itself when it pairs and when it connects."""

    device: Device
    capabilities: tuple[DeclaredCapability, ...] = ()
    pairing_methods: tuple[PairingMethod, ...] = (PairingMethod.PROVISIONING,)
    protocol: str = PROTOCOL
    software: Software = field(kw_only=True)
    tools: tuple[DeviceTool, ...] = field(default=(), kw_only=True)  # with `device.tools` only

    @property
    def names(self) -> frozenset[Capability]:
        return frozenset(c.name for c in self.capabilities)

    def to_json(self) -> dict[str, Any]:
        device = {"id": self.device.id, "model": self.device.model, "room": self.device.room}
        data: dict[str, Any] = {
            "protocol": self.protocol,
            "device": device | ({"brand": self.device.brand} if self.device.brand else {}),
            "capabilities": [{"name": c.name, **c.params} for c in self.capabilities],
            "pairing_methods": [m.value for m in self.pairing_methods],
            "software": {"name": self.software.name, "version": self.software.version},
        }
        if self.tools:
            data["tools"] = [t.to_json() for t in self.tools]
        return data

    @classmethod
    def from_json(cls, data: object) -> "Manifest":
        """Validate a manifest received from a device; anything unexpected is a `ContractError`."""
        if not isinstance(data, dict) or set(data) - _MANIFEST_KEYS:
            raise ContractError(
                "a manifest is an object with protocol, device, software, pairing_methods and capabilities"
            )
        protocol = data.get("protocol")
        if isinstance(protocol, str) and _PROTOCOL.match(protocol) and protocol not in PROTOCOLS:
            speaks = ", ".join(sorted(PROTOCOLS))
            raise ProtocolUnsupported(f"the device speaks {protocol}, this core {speaks}: update the device")
        if protocol not in PROTOCOLS:
            raise ContractError(f"unsupported protocol {protocol!r}, expected one of {sorted(PROTOCOLS)}")
        device = Device.from_json(data.get("device"))
        capabilities = data.get("capabilities", [])
        if not isinstance(capabilities, list) or len(capabilities) > MAX_CAPABILITIES:
            raise ContractError(f"capabilities must be a list of at most {MAX_CAPABILITIES} entries")
        declared = []
        for entry in capabilities:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not _CAPABILITY.match(name):
                raise ContractError(f"invalid capability {entry!r}: expected {{'name': 'family.feature', ...}}")
            declared.append(DeclaredCapability(Capability(name), {k: v for k, v in entry.items() if k != "name"}))
        if len({c.name for c in declared}) != len(declared):
            raise ContractError("a capability is declared twice")
        if "software" not in data:
            raise ContractError("a manifest names the software the device runs")
        software = Software.from_json(data["software"])
        tools = _tools(data["tools"], {c.name for c in declared}) if "tools" in data else ()
        methods = _methods(data.get("pairing_methods"))
        return cls(device, tuple(declared), methods, protocol, software=software, tools=tools)

    @staticmethod
    def json_schema() -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "protocol": {"const": PROTOCOL},
                "device": Device.json_schema(),
                "software": Software.json_schema(),
                "pairing_methods": {
                    "type": "array",
                    "items": {"enum": [m.value for m in PairingMethod]},
                    "minItems": 1,
                    "uniqueItems": True,
                },
                "capabilities": {
                    "type": "array",
                    "maxItems": MAX_CAPABILITIES,
                    "items": {
                        "type": "object",
                        "properties": {"name": {"type": "string", "pattern": _CAPABILITY.pattern}},
                        "required": ["name"],
                    },
                },
                "tools": {"type": "array", "maxItems": MAX_TOOLS, "items": DeviceTool.json_schema()},
            },
            "required": ["protocol", "device", "software", "pairing_methods"],
            "additionalProperties": False,
        }


_MANIFEST_KEYS = {"protocol", "device", "capabilities", "pairing_methods", "software", "tools"}


def _tools(data: object, declared: set[Capability]) -> tuple[DeviceTool, ...]:
    if TOOLS not in declared:
        raise ContractError(f"a device declares tools only with {TOOLS}")
    if not isinstance(data, list) or len(data) > MAX_TOOLS:
        raise ContractError(f"tools must be a list of at most {MAX_TOOLS} tools")
    tools = tuple(DeviceTool.from_json(t) for t in data)
    if len({t.name for t in tools}) != len(tools):
        raise ContractError("a tool is declared twice")
    return tools


def _methods(data: object) -> tuple[PairingMethod, ...]:
    values = {m.value for m in PairingMethod}
    if not isinstance(data, list) or not data or any(not isinstance(m, str) or m not in values for m in data):
        raise ContractError(f"pairing_methods must list at least one of {', '.join(sorted(values))}")
    if len(set(data)) != len(data):
        raise ContractError("a pairing method is declared twice")
    return tuple(PairingMethod(m) for m in data)


class Off(StrEnum):
    """Why a device's camera does not film now."""

    SWITCHED_OFF = "switched_off"  # its camera is switched off
    QUIET_HOURS = "quiet_hours"  # one of its quiet hours
    SOMEONE_HOME = "someone_home"  # someone it is off for is home, or presence cannot tell


@dataclass(frozen=True, slots=True)
class QuietHours:
    """A time slot when a camera does not film, in the household's time: from `start` to `end`, past midnight when
    `end` is not after `start` (a whole day when equal), starting on each of `days`."""

    days: tuple[Day, ...]
    start: time
    end: time

    def __post_init__(self) -> None:
        if not self.days:
            raise ContractError("quiet hours start on at least one day")

    def covers(self, now: datetime) -> bool:
        """Whether `now`, in the household's time, falls in this slot."""
        today, yesterday, moment = Day.of(now), Day.of(now - timedelta(days=1)), now.time()
        if self.start < self.end:
            return today in self.days and self.start <= moment < self.end
        return (today in self.days and moment >= self.start) or (yesterday in self.days and moment < self.end)


WEEK = tuple(Day)  # Monday first, as `datetime.weekday` counts


@dataclass(frozen=True, slots=True)
class Privacy:
    """When a device's camera does not film, besides its switch: during its `quiet` hours, and, when
    `off_when_home`, while one of `home_people` is home (the whole household when empty). Nothing by default: the
    camera films whenever someone allowed asks."""

    quiet: tuple[QuietHours, ...] = ()
    off_when_home: bool = False
    home_people: tuple[PersonId, ...] = ()


@dataclass(frozen=True, slots=True)
class MediaAccess:
    """Who of the household may watch a device or call through it, besides its owners, whether its camera may film
    at all, and when it does not (`privacy`). Set by whoever manages satellites; nobody, and no rule, by default."""

    viewers: frozenset[PersonId] = frozenset()
    callers: frozenset[PersonId] = frozenset()
    camera: bool = True
    privacy: Privacy = Privacy()

    def off(self, now: datetime, presence: Presence | None, household: Iterable[PersonId]) -> Off | None:
        """Why the camera does not film at `now` (in the household's time), `None` when it may: its switch, then its
        privacy rules. A person presence cannot place (untracked, unknown, or no presence at all) counts as home:
        a rule never films on a guess."""
        if not self.camera:
            return Off.SWITCHED_OFF
        if any(quiet.covers(now) for quiet in self.privacy.quiet):
            return Off.QUIET_HOURS
        if self.privacy.off_when_home:
            members = tuple(household)  # someone who left the household no longer counts, though still listed
            people = [p for p in self.privacy.home_people if p in members] if self.privacy.home_people else members
            if presence is None or any(presence.of(p).home is not False for p in people):
                return Off.SOMEONE_HOME
        return None


class Purpose(StrEnum):
    """Why a person opens a media session on a device."""

    VIEW = "view"  # watch what it films
    CALL = "call"  # talk through it and hear the room, with its video when the person may watch too


@dataclass(frozen=True, slots=True, kw_only=True)
class Satellite:
    """A paired device: where it is, what it last declared it can do and what a person withheld from it. Only its
    token's hash is kept."""

    id: str
    model: str  # as last declared
    room: str
    declared: frozenset[Capability]  # what it can do: declared at pairing, then at each connection
    withheld: frozenset[Capability] = frozenset()  # what a person refused it, declared or not (yet)
    token_hash: str
    paired_at: datetime
    software: Software  # what it runs: declared at pairing, then at each connection
    protocol: str  # the protocol version it speaks, as last declared
    brand: str | None = None  # as last declared
    name: str | None = None  # what the household calls it, given when it was added
    access: MediaAccess = field(default_factory=MediaAccess)
    awaits_answers: bool = True  # after a question said unprompted, the core may listen for the answer here (C9)

    @property
    def capabilities(self) -> frozenset[Capability]:
        """What it may do: an update of the device brings what it adds, never what was withheld."""
        return self.declared - self.withheld

    def declaring(self, manifest: Manifest) -> "Satellite":
        """The same pairing, with what the device says of itself now; its room stays the one it was paired in."""
        return replace(self, model=manifest.device.model, brand=manifest.device.brand, declared=manifest.names,
                       software=manifest.software, protocol=manifest.protocol)  # fmt: skip


class Wake(StrEnum):
    """What woke a device's microphone to the conversation, as it says (`observation.wake`)."""

    WORD = "word"  # its wake word, heard on the device
    MANUAL = "manual"  # a person's action on it: a button, a touch, its own program
    LISTEN = "listen"  # `intent.listen`, right after it played the core's question (W5)


MAX_WAKE_WORD = 64  # characters of the household's wake word, and of each of its variants
MAX_VARIANTS = 10  # other spellings of the word that wake a device too
# A wake word model's format, as its uploader names it (`livekit-v2`, `openwakeword`…): devices pick their engine by it.
FORMAT_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"


def same_word(a: str, b: str) -> bool:
    """Whether two spellings name the same word: case and spacing do not count."""
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


_TOKENS = re.compile(r"\w+(?:['\u2019-]\w+)*")  # a word, its inner apostrophes and hyphens with it
# Words heard before the wake word in the audio a device sends from before it (W3): about 1 s of lead-in, so a call
# ("hey", "dis") or the end of what someone else said, up to five words at a fast pace.
LEAD_WORDS = 5
_AFTER = re.compile(r"^[\s,.;:!?…\-\u2013\u2014\"'\u2019»”]+")  # what follows a name said alone: a pause


def _tidy(word: str) -> str:
    tidy = " ".join(word.split())
    if not 0 < len(tidy) <= MAX_WAKE_WORD:
        raise ContractError(f"a wake word is 1 to {MAX_WAKE_WORD} characters")
    if not _TOKENS.search(tidy):
        raise ContractError("a wake word has a letter or a digit")
    return tidy


class WakeSensitivity(StrEnum):
    """How readily devices wake on the household's word, as a person chooses it: fewer false wakes, balanced, or
    fewer misses. Devices take it as a number from 0 to 1 (`level`)."""

    LOW = "low"
    BALANCED = "balanced"
    HIGH = "high"

    @property
    def level(self) -> float:
        """What the protocol carries: higher wakes more easily, and by mistake more often."""
        return _LEVELS[self]


_LEVELS = {WakeSensitivity.LOW: 0.3, WakeSensitivity.BALANCED: 0.5, WakeSensitivity.HIGH: 0.7}


class WakeEngine(StrEnum):
    """How a device listens for the household's wake word, as it says (`observation.wake_word`)."""

    KEYWORDS = "keywords"  # keyword spotting: the word and its variants spelt out, no model of their own
    MODEL = "model"  # a model trained for that exact word
    NONE = "none"  # no wake word engine: it wakes by a person's action only


@dataclass(frozen=True, slots=True, kw_only=True)
class WakeModel:
    """A model trained elsewhere for the household's word, uploaded with its format and kept as a blob by its digest."""

    format: str  # what devices pick their engine by
    sha256: str
    size: int  # bytes
    word: str  # the word it was trained for: it serves no other
    added_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class WakeWord:
    """The household's wake word, one for every device: its variants (other spellings that wake a device too), its
    sensitivity, and the model trained for it if any."""

    word: str
    variants: tuple[str, ...] = ()
    sensitivity: WakeSensitivity = WakeSensitivity.BALANCED
    model: WakeModel | None = None

    @classmethod
    def checked(
        cls, word: str, variants: Iterable[str] = (), sensitivity: WakeSensitivity = WakeSensitivity.BALANCED
    ) -> "WakeWord":
        """The word and variants with their spaces tidied; a variant that repeats the word or another variant, whatever
        its case, is dropped. `ContractError` when a word is empty or longer than 64 characters, or when there are more
        than 10 variants, or when a word has no letter nor digit."""
        word = _tidy(word)
        kept: list[str] = []
        for variant in map(_tidy, variants):
            if not any(same_word(variant, known) for known in (word, *kept)):
                kept.append(variant)
        if len(kept) > MAX_VARIANTS:
            raise ContractError(f"a wake word has at most {MAX_VARIANTS} variants")
        return cls(word=word, variants=tuple(kept), sensitivity=sensitivity)

    def called(self, text: str) -> str | None:
        """`text` from after the first word or variant said within its first `LEAD_WORDS` words, and the pause after
        it: whoever said it called the assistant, and what came before it was heard before the call. Whole words
        match, whatever their case and accents, so a word that only starts the same is no call ("Riche idée");
        another spelling is a variant to add. Empty when nothing was said after it; `None` without it."""
        tokens = list(_TOKENS.finditer(text))
        heard = [folded(t.group()) for t in tokens]
        spellings = ([folded(t) for t in _TOKENS.findall(said)] for said in (self.word, *self.variants))
        words = [word for word in spellings if word]  # a device may report one without a word in it
        for start in range(LEAD_WORDS + 1):
            for word in words:
                end = start + len(word)
                if heard[start:end] == word:
                    rest = _AFTER.sub("", text[tokens[end - 1].end() :])
                    return rest if _TOKENS.search(rest) else ""
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class WakeWordReport:
    """How a device last said it listens for the household's word (`observation.wake_word`)."""

    word: str
    engine: WakeEngine
    error: str | None = None  # why it could not use the model, as the device said


class Meaning(StrEnum):
    """What an `intent.acknowledge` shows, without a word."""

    DONE = "done"  # a quick action was done, and nothing is said of it
    FAILED = "failed"  # the assistant could not answer


class SleepReason(StrEnum):
    """Why the core puts a device back to sleep (`intent.sleep`)."""

    ENDED = "ended"  # the person closed the conversation, or the assistant did
    NO_SPEECH = "no_speech"  # nothing was said to the assistant within the listening window


class Sleep(StrEnum):
    """Why a device's microphone closed to the conversation, as the journal tells it."""

    ENDED = "ended"
    NO_SPEECH = "no_speech"
    CANCELLED = "cancelled"  # the person cut it on the device (`observation.wake.cancelled`)
    LOST = "lost"  # its link or its audio went down


class LinkEnd(StrEnum):
    """Why a device's link ended."""

    LEFT = "left"  # the device closed it
    LOST = "lost"  # it stopped answering, or the connection broke
    REPLACED = "replaced"  # a newer link of the same device took over
    REVOKED = "revoked"  # its pairing was revoked
    PAIRED_AGAIN = "paired_again"  # the device was paired again: what the earlier pairing allowed ended with it
    STOPPED = "stopped"  # the core stopped


class UpdateState(StrEnum):
    """Where a device's own software stands, as it reports it (`update.status`)."""

    CURRENT = "current"  # it found nothing newer
    AVAILABLE = "available"  # a newer version can be installed: `version`
    INSTALLING = "installing"  # it installs `version`, then starts again on it
    FAILED = "failed"  # `version` did not install or did not start: it went back to the one it runs


@dataclass(frozen=True, slots=True)
class UpdateStatus:
    state: UpdateState
    version: str | None = None  # the newer version, for every state but `current`
    notes: str | None = None  # an https address of what that version changes, for people


class PairingStatus(StrEnum):
    PENDING = "pending"  # waiting for a proof: the device code typed in the admin, or an enrollment code
    APPROVED = "approved"  # a proof was accepted; the token is handed out with this status, once
    CLAIMED = "claimed"  # the device already received its token
    EXPIRED = "expired"  # too late, unknown or superseded: ask again


@dataclass(frozen=True, slots=True, kw_only=True)
class PairingTicket:
    """What the device gets when it asks to pair: it polls `id`, and presents `device_code` while pending
    (an approved ticket, paired with an enrollment code, has none)."""

    id: str
    status: PairingStatus
    expires_at: datetime
    device_code: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PairingState:
    status: PairingStatus
    token: str | None = None  # only with the first APPROVED answer
    satellite: Satellite | None = None
    identify: bool = False  # a person asked a pending device to make itself noticed, once


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingPairing:
    """A device waiting for a proof, as the admin shows it: never with its code, which proves the
    approver can see or hear the device."""

    id: str
    device: Device
    capabilities: frozenset[Capability]
    methods: tuple[PairingMethod, ...]
    expires_at: datetime
    software: Software

    @property
    def can_identify(self) -> bool:
        return IDENTIFY in self.capabilities


class AdditionStatus(StrEnum):
    ACTIVE = "active"  # waiting for its device
    COMPLETED = "completed"  # its device is paired
    CANCELLED = "cancelled"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True, kw_only=True)
class Addition:
    """A person adding a satellite from the admin, with the method they chose. With an enrollment
    method it holds the enrollment code, by its hash only, which pairs one device; with a device code
    method it waits for the person to type the code a device presents. Either way the device is paired
    named `name`, into `room` when set, without what is `withheld`."""

    id: str
    method: PairingMethod
    created_at: datetime
    expires_at: datetime
    status: AdditionStatus = AdditionStatus.ACTIVE
    code_hash: str | None = None  # enrollment methods only
    name: str | None = None
    room: str | None = None
    withheld: frozenset[Capability] = frozenset()
    created_by: PersonId | None = None
    device_id: str | None = None  # the device it paired, once completed


@dataclass(frozen=True, slots=True, kw_only=True)
class StartedAddition:
    """A new addition and, for an enrollment method, its code in clear this once."""

    addition: Addition
    code: str | None = None
