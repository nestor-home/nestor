"""Satellite events: pairings, enrollment codes, connections and the observations devices report.
Never a token, never a code in clear: only their hashes."""

from datetime import datetime
from enum import StrEnum

from nestor.core import Capability, Event, PersonId
from nestor.modules.journal import FileRef
from nestor.modules.satellites.types import (
    Device,
    LinkEnd,
    Off,
    PairingMethod,
    Privacy,
    Proof,
    Sleep,
    Software,
    UpdateState,
    Wake,
    WakeEngine,
    WakeSensitivity,
)


class SatellitePairingRequested(Event, event_type="satellite.pairing.requested"):
    """A device asked to pair, declaring how a person can pair it (`methods`)."""

    pairing_id: str
    device: Device
    capabilities: tuple[Capability, ...]
    expires_at: datetime
    methods: tuple[PairingMethod, ...]


class SatellitePaired(Event, event_type="satellite.paired"):
    """A proof was accepted; pairing the same device again replaces its token."""

    pairing_id: str
    device: Device  # its room is where it was paired: an enrollment code may have chosen it
    capabilities: tuple[Capability, ...]  # what it declared
    withheld: tuple[Capability, ...]  # what the person refused it, now and whenever it declares it later
    token_hash: str  # SHA-256 of a 256-bit random token: enough to check it, useless to forge it
    proof: Proof
    method: PairingMethod | None = None  # how the person paired it, when known
    addition_id: str | None = None  # the addition it completed
    name: str | None = None  # what the household calls it
    approved_by: PersonId | None = None  # who typed its code, or made the enrollment code
    software: Software  # what it declared at pairing
    protocol: str


class SatelliteRevoked(Event, event_type="satellite.revoked"):
    device_id: str
    revoked_by: PersonId | None = None


class SatelliteIdentifyRequested(Event, event_type="satellite.identify.requested"):
    """A person asked a device to make itself noticed: a paired one (`device_id`) or a pending one."""

    device_id: str
    pairing_id: str | None = None  # set for a device still waiting to be paired
    requested_by: PersonId | None = None


class SatelliteAdditionStarted(Event, event_type="satellite.addition.started"):
    """A person started adding a satellite with `method`; an enrollment method makes a code."""

    addition_id: str
    method: PairingMethod
    expires_at: datetime
    code_hash: str | None = None  # SHA-256 of the enrollment code
    name: str | None = None
    room: str | None = None  # the room the device will be paired into, instead of the one it declares
    withheld: tuple[Capability, ...] = ()  # what the device will be refused, whatever it declares
    created_by: PersonId | None = None


class SatelliteAdditionCompleted(Event, event_type="satellite.addition.completed"):
    addition_id: str
    pairing_id: str
    device_id: str


class SatelliteAdditionCancelled(Event, event_type="satellite.addition.cancelled"):
    addition_id: str
    cancelled_by: PersonId | None = None


class SatelliteAdditionExpired(Event, event_type="satellite.addition.expired"):
    addition_id: str


class SatelliteEnrollmentRefused(Event, event_type="satellite.enrollment.refused"):
    """A device presented an enrollment code that pairs nothing (attempts are rate-limited)."""

    device_id: str
    reason: str  # unknown, expired, used or cancelled
    addition_id: str | None = None  # the addition the code belonged to, when it was one
    address: str | None = None  # the network address it came from


class SatelliteConnected(Event, event_type="satellite.connected"):
    device_id: str
    room: str
    model: str
    brand: str | None = None
    capabilities: tuple[Capability, ...]  # what it declares now: an update may add some
    software: Software  # what it runs now: its version changes here after an update
    protocol: str


class SatelliteUpdateRequested(Event, event_type="satellite.update.requested"):
    """A person asked a device to install a newer version of its software (it reported that version)."""

    device_id: str
    running: str  # the version it ran when asked
    target: str  # the version it was asked to install
    requested_by: PersonId | None = None


class SatelliteUpdateReported(Event, event_type="satellite.update.reported"):
    """What a device found about its software, or how installing a version went: once it starts
    again on it, its next `SatelliteConnected` carries the new version."""

    device_id: str
    state: UpdateState
    target: str | None = None  # the newer version, for every state but `current`


class SatelliteDisconnected(Event, event_type="satellite.disconnected"):
    device_id: str
    room: str
    reason: LinkEnd


class SatelliteAudioConnected(Event, event_type="satellite.audio.connected"):
    """A linked device's audio is up: the core can hear it once it wakes, and speak through it."""

    device_id: str
    room: str


class AudioEnd(StrEnum):
    """Why a device's audio went down."""

    CLOSED = "closed"  # its connection ended: the device or its link left, a newer connection took over, the core stops
    UNREACHABLE = "unreachable"  # its connection was not up in time: no path between the device and the core


class SatelliteAudioDisconnected(Event, event_type="satellite.audio.disconnected"):
    """A device's audio went down, or never came up (`unreachable`)."""

    device_id: str
    room: str
    reason: AudioEnd


class SatelliteWoke(Event, event_type="satellite.woke"):
    """A device's microphone opened to the conversation, until `SatelliteSlept`."""

    device_id: str
    room: str
    by: Wake
    word: str | None = None  # the wake word it heard, with `by: word`
    score: float | None = None  # how sure it was of the word, 0 to 1


class SatelliteSlept(Event, event_type="satellite.slept"):
    """A device's microphone closed to the conversation; `turn`: a turn was said to the assistant while it was open (a
    wake without one is a false wake, or a call nobody followed)."""

    device_id: str
    room: str
    reason: Sleep
    turn: bool


class SatelliteAnswersSet(Event, event_type="satellite.answers.set"):
    """Whether the core may listen on the device for the answer to a question it says there unprompted."""

    device_id: str
    awaits: bool
    by: PersonId | None = None


class WakeWordSet(Event, event_type="wake_word.set"):
    """The household's wake word, its variants or its sensitivity changed: every device listens for it from now on."""

    word: str
    variants: tuple[str, ...]
    sensitivity: WakeSensitivity
    by: PersonId | None = None


class WakeModelAdded(Event, event_type="wake_word.model.added"):
    """A model trained elsewhere for the household's word was uploaded with its format: devices with an engine for
    that format use it instead of keyword spotting. Its file is a blob, by its digest."""

    format: str
    sha256: str
    size: int
    word: str  # the word it was trained for
    by: PersonId | None = None


class WakeModelRemoved(Event, event_type="wake_word.model.removed"):
    """The model was removed, or dropped with the word it was trained for: devices go back to keyword spotting."""

    sha256: str
    by: PersonId | None = None


class SatelliteWakeWord(Event, event_type="satellite.wake_word"):
    """How a device listens for the household's word, as it said once it applied it (`observation.wake_word`);
    written when that changes."""

    device_id: str
    room: str
    word: str
    engine: WakeEngine
    error: str | None = None  # why the model could not be used


class PersonDetected(Event, event_type="observation.person.detected"):
    """People seen by a satellite's own detector (no image leaves the device)."""

    device_id: str
    room: str
    count: int
    confidence: float


class SatelliteMediaAccessSet(Event, event_type="satellite.media.access.set"):
    """Who may watch the device or call through it besides its owners, whether its camera may film, and when it does
    not (`privacy`)."""

    device_id: str
    viewers: tuple[PersonId, ...] = ()
    callers: tuple[PersonId, ...] = ()
    camera: bool = True
    privacy: Privacy = Privacy()
    by: PersonId | None = None


class MediaEnd(StrEnum):
    """Why a media session ended."""

    CLOSED = "closed"  # whoever opened it closed it
    TIMED_OUT = "timed_out"  # its longest duration passed
    SIGNED_OUT = "signed_out"  # the admin session it belonged to ended (signed out, expired, revoked)
    ACCESS_CHANGED = "access_changed"  # the device no longer lets its person do it
    CAMERA_OFF = "camera_off"  # its camera stopped filming: switched off, quiet hours, someone home (`off`)
    DEVICE_LEFT = "device_left"  # the device's link or connection went down
    UNREACHABLE = "unreachable"  # a connection was not up in time: no path between the device or browser and the core
    FAILED = "failed"  # it could not be set up: the device did not answer, or refused the offer


class MediaSessionOpened(Event, event_type="media.session.opened"):
    """A person watches a device (`video`) or calls through it (`audio`, both ways), until `MediaSessionClosed`."""

    session_id: str
    device_id: str
    room: str
    video: bool
    audio: bool
    max_s: int
    person: PersonId | None = None
    account_id: str | None = None


class MediaSessionClosed(Event, event_type="media.session.closed"):
    session_id: str
    device_id: str
    room: str
    duration_s: float
    reason: MediaEnd
    off: Off | None = None  # why its camera stopped, when that ended it


class SnapshotTaken(Event, event_type="media.snapshot.taken"):
    """A still picture of what a device films, for a person (`account_id`) or for the agent asked by `person`."""

    device_id: str
    room: str
    file: FileRef
    person: PersonId | None = None
    account_id: str | None = None
