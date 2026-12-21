"""Journal entries as messages: what happened, to whom, through which channel, and why.

Each built-in event has its own message (`journal-*`, in `nestor/locales/*/journal.ftl`); any other
event gets `journal-<its type>` with its plain fields as arguments, so a plugin describes its events
by shipping that message. Raw content (what someone said, a tool's output) stays raw in `detail`.
"""

import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from nestor.admin.presentation.phrasebook import Phrasebook
from nestor.core import ContractError, Event, Money, PersonId, shorten
from nestor.core.i18n import Message
from nestor.modules.accounts import (
    AccountCreated,
    AccountDisabled,
    AccountEnabled,
    AccountInvited,
    AccountLocaleChanged,
    AccountLogin,
    AccountPasswordChanged,
    AccountRoleChanged,
    Accounts,
    InvitationRevoked,
)
from nestor.modules.channels import Address, AttachmentKind
from nestor.modules.cognition import ModelFellBack
from nestor.modules.cognition.delegation import (
    ExecutorCalled,
    ExecutorKeyIssued,
    ExecutorKeyRevoked,
    TaskArchived,
    TaskCreated,
    TaskNoted,
    TaskReminded,
    TaskRenamed,
    TaskSteered,
    TurnAttached,
    TurnDelivered,
    TurnEnded,
    TurnFileAdded,
    TurnRetried,
    TurnStarted,
    TurnStatus,
    TurnStepped,
    TurnStopRequested,
)
from nestor.modules.cognition.tools import ResultStored, ToolCalled, ToolCompleted, ToolDeferred, ToolReturned
from nestor.modules.connectors import ConnectionChanged, ConnectionCreated, ConnectionRemoved
from nestor.modules.conversation import (
    About,
    AnswerAbandoned,
    AnswerAttached,
    AnswerCut,
    AnswerFailed,
    AnswerWithheld,
    AssistantTurn,
    Attached,
    ConversationCompacted,
    HandledAtHome,
    MessageReacted,
    NotificationTurn,
    PassedByHome,
    SpeakerDeclared,
    UserTurn,
)
from nestor.modules.home import PresenceChanged
from nestor.modules.household import Household
from nestor.modules.identity import VoiceEnrolled, VoiceForgotten, VoiceLearningChanged
from nestor.modules.initiative import (
    AlertCreated,
    AlertEnded,
    AlertRang,
    AlertSorted,
    Delivered,
    DeliveryConsidered,
    DeliveryFailed,
    DeliveryWithheld,
    DoNotDisturbEnded,
    DoNotDisturbStarted,
    MessageDelivered,
    MessageRequested,
    MessageUndelivered,
    ToolResultDelivered,
)
from nestor.modules.initiative.confirmations import ConfirmationAnswered, ConfirmationRequested
from nestor.modules.journal import Entry, FileRef
from nestor.modules.memory import (
    MemoryCorrected,
    MemoryForgotten,
    MemoryMoved,
    MemoryRecorded,
    MemoryRetired,
    MemoryUpkept,
    Place,
)
from nestor.modules.memory.episodes import EpisodeSummarized
from nestor.modules.push import PushExpired, PushSent, PushSubscribed, PushUnsubscribed
from nestor.modules.satellites import (
    AudioEnd,
    MediaEnd,
    MediaSessionClosed,
    MediaSessionOpened,
    PersonDetected,
    SatelliteAdditionCancelled,
    SatelliteAdditionCompleted,
    SatelliteAdditionExpired,
    SatelliteAdditionStarted,
    SatelliteAnswersSet,
    SatelliteAudioConnected,
    SatelliteAudioDisconnected,
    SatelliteConnected,
    SatelliteDisconnected,
    SatelliteEnrollmentRefused,
    SatelliteIdentifyRequested,
    SatelliteMediaAccessSet,
    SatellitePaired,
    SatellitePairingRequested,
    SatelliteRevoked,
    SatelliteSlept,
    SatelliteUpdateReported,
    SatelliteUpdateRequested,
    SatelliteWakeWord,
    SatelliteWoke,
    SnapshotTaken,
    UpdateState,
    WakeModelAdded,
    WakeModelRemoved,
    WakeWordSet,
)
from nestor.modules.system import ConfigChanged, RestartRequested, SecretChanged, UpdateFailed, UpdateRequested
from nestor.modules.usage import CallPurpose, UsageRecorded

log = logging.getLogger(__name__)
DETAIL_LIMIT = 600
CLI = "cli"  # who did it, for an effect asked from the command line rather than by an account


class Tone(StrEnum):
    NORMAL = "normal"
    DECISION = "decision"  # why the assistant spoke up
    WARNING = "warning"  # a failure worth a look


class Kind(StrEnum):
    """What the journal groups entries by: the facets of its filters, one per category, and `other`."""

    CONVERSATION = "conversation"
    DELIVERY = "delivery"
    TOOL = "tool"
    TASK = "task"
    ALERT = "alert"
    MEMORY = "memory"
    CONNECTION = "connection"
    PRESENCE = "presence"
    SATELLITE = "satellite"
    VOICE = "voice"
    OBSERVATION = "observation"
    ACCOUNT = "account"
    USAGE = "usage"  # what each call to a model cost
    OTHER = "other"  # an event of no category: a plugin's, or a type this version does not know


CATEGORIES: Mapping[Kind, tuple[type[Event], ...]] = {
    Kind.CONVERSATION: (
        UserTurn,
        NotificationTurn,
        AssistantTurn,
        AnswerAttached,
        AnswerAbandoned,
        AnswerFailed,
        AnswerCut,
        AnswerWithheld,
        HandledAtHome,
        PassedByHome,
        MessageReacted,
        ConversationCompacted,
        ModelFellBack,
    ),
    Kind.DELIVERY: (
        DeliveryConsidered,
        Delivered,
        DeliveryWithheld,
        DeliveryFailed,
        DoNotDisturbStarted,
        DoNotDisturbEnded,
        MessageRequested,
        MessageDelivered,
        MessageUndelivered,
        PushSubscribed,
        PushUnsubscribed,
        PushExpired,
        PushSent,
    ),
    Kind.TOOL: (
        ToolCalled,
        ToolCompleted,
        ToolDeferred,
        ToolReturned,
        ResultStored,
        ToolResultDelivered,
        ConfirmationRequested,
        ConfirmationAnswered,
    ),
    Kind.TASK: (
        TaskCreated,
        TaskRenamed,
        TaskArchived,
        TurnStarted,
        TurnAttached,
        TurnRetried,
        TurnStepped,
        TaskSteered,
        TurnFileAdded,
        TaskNoted,
        TurnStopRequested,
        TurnEnded,
        TurnDelivered,
        TaskReminded,
        ExecutorCalled,
        ExecutorKeyIssued,
        ExecutorKeyRevoked,
    ),
    Kind.ALERT: (AlertCreated, AlertSorted, AlertRang, AlertEnded),
    Kind.MEMORY: (
        MemoryRecorded,
        MemoryCorrected,
        MemoryMoved,
        MemoryForgotten,
        MemoryRetired,
        MemoryUpkept,
        EpisodeSummarized,
    ),
    Kind.CONNECTION: (ConnectionCreated, ConnectionChanged, ConnectionRemoved),
    Kind.PRESENCE: (PresenceChanged,),
    Kind.SATELLITE: (
        SatellitePairingRequested,
        SatellitePaired,
        SatelliteRevoked,
        SatelliteConnected,
        SatelliteDisconnected,
        SatelliteAudioConnected,
        SatelliteAudioDisconnected,
        SatelliteWoke,
        SatelliteSlept,
        SatelliteAnswersSet,
        SatelliteWakeWord,
        WakeWordSet,
        WakeModelAdded,
        WakeModelRemoved,
        SatelliteUpdateRequested,
        SatelliteUpdateReported,
        SatelliteAdditionStarted,
        SatelliteAdditionCompleted,
        SatelliteAdditionCancelled,
        SatelliteAdditionExpired,
        SatelliteEnrollmentRefused,
        SatelliteIdentifyRequested,
        SatelliteMediaAccessSet,
        MediaSessionOpened,
        MediaSessionClosed,
        SnapshotTaken,
    ),
    Kind.VOICE: (SpeakerDeclared, VoiceEnrolled, VoiceForgotten, VoiceLearningChanged),
    Kind.OBSERVATION: (PersonDetected,),
    Kind.ACCOUNT: (
        AccountCreated,
        AccountRoleChanged,
        AccountDisabled,
        AccountEnabled,
        AccountPasswordChanged,
        AccountLocaleChanged,
        AccountInvited,
        InvitationRevoked,
        AccountLogin,
    ),
    Kind.USAGE: (UsageRecorded,),
}
if missing := set(Kind) - {Kind.OTHER} - set(CATEGORIES):
    raise ContractError(f"journal kinds without events: {sorted(missing)}")


@dataclass(frozen=True, slots=True, kw_only=True)
class Line:
    at: datetime
    kind: Kind
    message: Message  # the summary
    detail: str = ""  # raw content: what was said, a tool's output (never translated)
    detail_message: Message | None = None  # a detail that is a sentence of ours
    reason: Message | None = None  # the decision's reason, shown prominently
    people: frozenset[PersonId] = field(default_factory=frozenset)
    channels: frozenset[str] = field(default_factory=frozenset)
    tone: Tone = Tone.NORMAL
    room: str | None = None  # where it happened, when the event says
    tool: str | None = None  # the tool called
    outcome: tuple[bool, float] | None = None  # (succeeded, seconds) of a tool call or a task
    attachments: tuple[Attached, ...] = ()  # the files a person sent with their message


def unknown_message(event_type: str, fields: Mapping[str, object] | None = None) -> Message:
    """`plugin.thing.happened` → `journal-plugin-thing-happened`, with the plain fields as arguments."""
    args = {k: v for k, v in (fields or {}).items() if isinstance(v, str | int | float) and not isinstance(v, bool)}
    return Message(f"journal-{re.sub(r'[._]', '-', event_type)}", {**args, "type": event_type})


def subject(about: About, *, follow_up: bool = False) -> dict[str, str]:
    """What an unprompted message was about, as arguments of `journal-subject`: `task 3f2a completed`, `tool c1
    returned` (a call that went on in the background), `alert a1`, `message 7c undelivered` (telling whoever
    asked that it did not get through)."""
    return {"subject": about.source.value, "id": about.id, "status": about.status, "follow_up": _yes(follow_up)}


def _room(event: Event) -> str | None:
    """The room an event names: its own `room`, or its device's (satellite events)."""
    room = getattr(event, "room", None)
    device = getattr(event, "device", None)
    return room if isinstance(room, str) else getattr(device, "room", None)


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


class EventDescriber:
    """Describes entries for one reader: capability lists are named in the reader's language."""

    def __init__(
        self, household: Household, assistant: str, phrasebook: Phrasebook, accounts: Accounts | None = None
    ) -> None:
        self.household, self.assistant, self.phrasebook, self.accounts = household, assistant, phrasebook, accounts
        self._categories = {e: kind for kind, events in CATEGORIES.items() for e in events}
        self._describers: Mapping[type[Event], Callable[..., Line]] = {
            UserTurn: self._user_turn,
            NotificationTurn: lambda e: self._line(
                e,
                Message("journal-notification-turn", {**subject(e.about), "assistant": self.assistant}),
                detail=e.text,
                people=[e.person],
                channels=[e.address],
            ),
            AssistantTurn: lambda e: self._line(
                e,
                Message.of(
                    "journal-assistant-interrupted" if e.interrupted else "journal-assistant-answered",
                    assistant=self.assistant,
                ),
                detail=e.text,
                channels=[e.address],
            ),
            HandledAtHome: lambda e: self._line(
                e,
                Message.of("journal-handled-at-home", outcome=e.outcome),
                detail=e.speech or e.done,
                channels=[e.address],
            ),
            PassedByHome: lambda e: self._line(
                e, Message.of("journal-passed-by-home", reason=e.reason), channels=[e.address]
            ),
            AnswerWithheld: lambda e: self._line(
                e,
                Message.of("journal-answer-withheld", assistant=self.assistant, checked=_yes(e.checked)),
                detail=e.reason,
                channels=[e.address],
            ),
            MessageReacted: lambda e: self._line(
                e,
                Message.of(
                    "journal-reacted" if e.emoji else "journal-reaction-removed",
                    who=self.name(e.person) or self.assistant,
                    emoji=e.emoji or "",
                ),
                people=[e.person],
                channels=[e.address],
            ),
            AnswerAbandoned: lambda e: self._line(
                e, Message.of("journal-answer-abandoned", assistant=self.assistant), channels=[e.address]
            ),
            AnswerFailed: lambda e: self._line(
                e,
                Message.of("journal-answer-failed", assistant=self.assistant),
                detail=e.reason,
                channels=[e.address],
                tone=Tone.WARNING,
            ),
            UsageRecorded: lambda e: self._line(
                e,
                Message.of(
                    "journal-usage-recorded" if e.cost_nusd is not None else "journal-usage-unknown",
                    consumer=e.consumer,
                    purpose=e.purpose,
                    cost=float(Money(e.cost_nusd or 0).dollars),
                ),
                people=[e.person],
                tone=Tone.WARNING if e.purpose is CallPurpose.UNATTRIBUTED else Tone.NORMAL,
            ),
            ModelFellBack: lambda e: self._line(
                e,
                Message.of("journal-model-fell-back", model=e.model, fallback=e.fallback),
                detail=e.error,
                tone=Tone.WARNING,
            ),
            AnswerAttached: lambda e: self._line(
                e,
                Message.of(
                    "journal-answer-voiced"
                    if any(f.kind is AttachmentKind.VOICE for f in e.files)
                    else "journal-answer-files",
                    assistant=self.assistant,
                    count=len(e.files),
                ),
                attachments=e.files,
            ),
            AnswerCut: lambda e: self._line(
                e, Message.of("journal-answer-cut"), detail_message=Message.of("journal-detail-heard", heard=e.heard)
            ),
            ConversationCompacted: lambda e: self._line(
                e,
                Message.of("journal-conversation-compacted", assistant=self.assistant),
                detail=e.summary,
                channels=[e.address],
            ),
            ToolCalled: lambda e: self._line(
                e,
                Message.of("journal-tool-called", tool=e.name),
                detail=json.dumps(dict(e.arguments), ensure_ascii=False, default=str),
                people=[e.person],
                channels=[e.address],
                tool=e.name,
            ),
            ToolCompleted: self._tool_completed,
            ToolDeferred: lambda e: self._line(
                e,
                Message.of("journal-tool-deferred", tool=e.name),
                people=[e.person],
                channels=[e.address],
                tool=e.name,
            ),
            ToolReturned: self._tool_returned,
            ResultStored: lambda e: self._line(e, Message.of("journal-tool-result-stored", size=e.size)),
            ToolResultDelivered: lambda e: self._line(
                e, Message.of("journal-tool-result-delivered", tool=e.tool), channels=[e.address], tool=e.tool
            ),
            TaskCreated: lambda e: self._line(
                e,
                Message.of("journal-task-created", task=e.task_id, executor=e.executor, title=e.title),
                detail=e.instruction,
                people=[e.owner, e.by],
                channels=[e.origin],
                attachments=_made(e.given),
            ),
            TaskRenamed: lambda e: self._line(
                e, Message.of("journal-task-renamed", task=e.task_id, title=e.title), people=[e.by]
            ),
            TaskArchived: lambda e: self._line(e, Message.of("journal-task-archived", task=e.task_id), people=[e.by]),
            TurnStarted: lambda e: self._line(
                e,
                Message.of("journal-task-turn-started", task=e.task_id),
                detail=e.instruction,
                people=[e.by],
                attachments=_made(e.given),
            ),
            TurnAttached: lambda e: self._line(e, Message.of("journal-task-turn-attached", task=e.task_id)),
            TurnRetried: lambda e: self._line(
                e, Message.of("journal-task-turn-retried", task=e.task_id), detail=e.error, tone=Tone.WARNING
            ),
            TurnStepped: lambda e: self._line(e, Message.of("journal-task-turn-step", task=e.task_id), detail=e.step),
            TaskSteered: lambda e: self._line(
                e,
                Message.of("journal-task-steered", task=e.task_id, taken=_yes(e.taken)),
                detail=e.instruction,
                people=[e.by],
            ),
            TurnFileAdded: lambda e: self._line(
                e,
                Message.of("journal-task-turn-file-added", task=e.task_id),
                detail=e.file.name,
                attachments=_made((e.file,)),
            ),
            TaskNoted: lambda e: self._line(e, Message.of("journal-task-noted", task=e.task_id), detail=e.text),
            ExecutorCalled: lambda e: self._line(
                e,
                Message.of("journal-executor-called", executor=e.executor, tool=e.tool, ok=_yes(e.ok)),
                detail=e.task_id or "",
                tone=Tone.NORMAL if e.ok else Tone.WARNING,
            ),
            ExecutorKeyIssued: lambda e: self._line(e, Message.of("journal-executor-key-issued", executor=e.executor)),
            ExecutorKeyRevoked: lambda e: self._line(
                e, Message.of("journal-executor-key-revoked", executor=e.executor)
            ),
            TurnStopRequested: lambda e: self._line(
                e, Message.of("journal-task-turn-stop-requested", task=e.task_id), people=[e.by]
            ),
            TurnEnded: lambda e: self._line(
                e,
                Message.of("journal-task-turn-ended", task=e.task_id, status=e.status, seconds=e.duration_s),
                detail=e.question or e.error or e.result or "",
                tone=Tone.WARNING if e.status in (TurnStatus.FAILED, TurnStatus.ASKED) else Tone.NORMAL,
                outcome=(e.status is not TurnStatus.FAILED, e.duration_s),
                attachments=_made(e.files),
            ),
            TurnDelivered: lambda e: self._line(
                e, Message.of("journal-task-turn-delivered", task=e.task_id), channels=[e.address]
            ),
            TaskReminded: lambda e: self._line(e, Message.of("journal-task-reminded", task=e.task_id)),
            DeliveryConsidered: self._considered,
            DoNotDisturbStarted: lambda e: self._line(
                e,
                Message.of(
                    "journal-do-not-disturb-started", where="rooms" if e.rooms else "home", rooms=", ".join(e.rooms)
                ),
                people=[e.by],
            ),
            DoNotDisturbEnded: lambda e: self._line(
                e, Message.of("journal-do-not-disturb-ended", reason=e.reason.value), people=[e.by]
            ),
            MessageRequested: lambda e: self._line(
                e,
                Message.of(
                    "journal-message-requested", to=self.name(e.to), by=self.name(e.requested_by) or self.assistant
                ),
                detail=e.text,
                people=[e.requested_by, e.to],
                channels=[e.origin],
            ),
            MessageDelivered: lambda e: self._line(
                e, Message.of("journal-message-delivered", id=e.message_id), channels=[e.address]
            ),
            MessageUndelivered: lambda e: self._line(
                e, Message.of("journal-message-undelivered", id=e.message_id), tone=Tone.WARNING
            ),
            Delivered: lambda e: self._line(
                e,
                Message("journal-delivered", subject(e.about, follow_up=e.follow_up)),
                people=[e.person],
                channels=[e.address],
            ),
            DeliveryWithheld: lambda e: self._line(
                e,
                Message("journal-delivery-withheld", subject(e.about)),
                detail=e.reason,
                people=[e.person],
                channels=[e.address],
            ),
            DeliveryFailed: lambda e: self._line(
                e,
                Message("journal-delivery-failed", subject(e.about)),
                detail_message=Message.of(
                    "journal-detail-tried", tried=", ".join(str(a) for a in e.tried), count=len(e.tried)
                ),
                people=[e.person],
                channels=e.tried,
                tone=Tone.WARNING,
            ),
            AlertCreated: lambda e: self._line(
                e,
                Message.of(
                    "journal-alert-created",
                    trigger=e.alert.trigger,
                    kinds=", ".join(e.kinds),
                    title=e.title,
                ),
                detail="\n".join(filter(None, (e.condition, e.instruction))),
                people=[e.owner],
                channels=[e.created_in],
            ),
            AlertSorted: lambda e: self._line(
                e,
                Message.of(
                    "journal-alert-sorted",
                    item=e.item_title,
                    matched=len(e.matched),
                    asked=len(e.asked),
                    unsorted=_yes(e.unsorted),
                ),
                tone=Tone.WARNING if e.unsorted else Tone.NORMAL,
            ),
            AlertRang: lambda e: self._line(
                e,
                Message.of(
                    "journal-alert-rang",
                    alert=e.alert_id,
                    cause=e.cause,
                    item=e.item_title or "",
                    kind=e.item_kind or "",
                ),
                detail=e.summary,
            ),
            AlertEnded: lambda e: self._line(
                e, Message.of("journal-alert-ended", alert=e.alert_id, reason=e.reason), people=[e.by]
            ),
            MemoryRecorded: lambda e: self._line(
                e,
                Message.of(
                    "journal-memory-recorded",
                    drawn=_yes(e.episode is not None),
                    kept=_yes(e.task is not None),
                    **self._place(e.place),
                ),
                detail=e.text,
                people=[Place.parse(e.place).person, e.told_by],
                channels=[e.learnt_in],
            ),
            MemoryCorrected: lambda e: self._line(
                e,
                Message.of("journal-memory-corrected", merged=len(e.merged)),
                detail=e.text,
                people=[e.by],
            ),
            MemoryMoved: lambda e: self._line(
                e, Message.of("journal-memory-moved", **self._place(e.place)), people=[e.by]
            ),
            MemoryForgotten: lambda e: self._line(e, Message.of("journal-memory-forgotten"), people=[e.by]),
            MemoryRetired: lambda e: self._line(
                e,
                Message.of("journal-memory-retired", reason=e.reason.value, tie=(e.tied_to or "").partition(":")[0]),
                detail=f"{e.text} ({e.why})" if e.why else e.text,
                people=[Place.parse(e.place).person],
            ),
            MemoryUpkept: lambda e: self._line(
                e,
                Message.of("journal-memory-upkept", merged=e.merged, retired=e.retired, failed=len(e.failed)),
                tone=Tone.WARNING if e.failed else Tone.NORMAL,
            ),
            EpisodeSummarized: lambda e: self._line(
                e,
                Message.of("journal-episode-summarized", kept=_yes(bool(e.summary))),
                detail=e.summary,
                people=e.participants,
                channels=[e.address],
            ),
            ConnectionCreated: lambda e: self._line(
                e, Message.of("journal-connection-created", account=e.account, kind=e.kind), people=[e.owner]
            ),
            ConnectionChanged: lambda e: self._line(
                e,
                Message.of("journal-connection-changed", connection=e.connection_id, status=e.status),
                detail_message=e.reason,
                tone=Tone.NORMAL if e.status == "connected" else Tone.WARNING,
            ),
            ConnectionRemoved: lambda e: self._line(
                e, Message.of("journal-connection-removed", connection=e.connection_id)
            ),
            PresenceChanged: self._presence,
            SatellitePairingRequested: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-pairing-requested", device=e.device.id, model=e.device.model, room=e.device.room
                ),
                detail_message=self._capabilities("journal-detail-declares", e.capabilities),
            ),
            SatellitePaired: lambda e: self._line(
                e,
                Message.of("journal-satellite-paired", device=e.device.id, room=e.device.room, proof=e.proof.value),
                detail_message=self._capabilities("journal-detail-allowed", e.capabilities),
                people=[e.approved_by],
            ),
            SatelliteAdditionStarted: lambda e: self._line(
                e,
                Message.of("journal-satellite-addition-started", proof=e.method.proof.value),
                people=[e.created_by],
                room=e.room,
            ),
            SatelliteAdditionCompleted: lambda e: self._line(
                e, Message.of("journal-satellite-addition-completed", device=e.device_id)
            ),
            SatelliteAdditionCancelled: lambda e: self._line(
                e, Message.of("journal-satellite-addition-cancelled"), people=[e.cancelled_by]
            ),
            SatelliteAdditionExpired: lambda e: self._line(e, Message.of("journal-satellite-addition-expired")),
            SatelliteEnrollmentRefused: lambda e: self._line(
                e,
                Message.of("journal-satellite-enrollment-refused", device=e.device_id, reason=e.reason),
                tone=Tone.WARNING,
            ),
            SatelliteIdentifyRequested: lambda e: self._line(
                e, Message.of("journal-satellite-identify-requested", device=e.device_id), people=[e.requested_by]
            ),
            SatelliteMediaAccessSet: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-media-access",
                    device=e.device_id,
                    viewers=len(e.viewers),
                    callers=len(e.callers),
                    camera="on" if e.camera else "off",
                ),
                people=[e.by],
            ),
            MediaSessionOpened: lambda e: self._line(
                e,
                Message.of(
                    "journal-media-opened", device=e.device_id, purpose="call" if e.audio else "view", room=e.room
                ),
                people=[e.person],
                room=e.room,
            ),
            MediaSessionClosed: lambda e: self._line(
                e,
                Message.of(
                    "journal-media-closed",
                    device=e.device_id,
                    seconds=round(e.duration_s),
                    reason=e.reason,
                    off=e.off or "",
                ),
                room=e.room,
                tone=Tone.WARNING if e.reason in (MediaEnd.FAILED, MediaEnd.UNREACHABLE) else Tone.NORMAL,
            ),
            SnapshotTaken: lambda e: self._line(
                e,
                Message.of("journal-media-snapshot", device=e.device_id, room=e.room),
                people=[e.person],
                room=e.room,
                attachments=_made((e.file,)),
            ),
            SatelliteRevoked: lambda e: self._line(
                e,
                Message.of("journal-satellite-revoked", device=e.device_id),
                people=[e.revoked_by],
                tone=Tone.WARNING,
            ),
            SatelliteConnected: lambda e: self._line(
                e,
                Message.of("journal-satellite-connected", device=e.device_id, room=e.room),
                detail_message=Message.of("journal-detail-software", name=e.software.name, version=e.software.version),
            ),
            SatelliteUpdateRequested: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-update-requested", device=e.device_id, running=e.running, target=e.target
                ),
                people=[e.requested_by],
            ),
            SatelliteUpdateReported: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-update-reported", device=e.device_id, state=e.state.value, target=e.target or ""
                ),
                tone=Tone.WARNING if e.state is UpdateState.FAILED else Tone.NORMAL,
            ),
            SatelliteDisconnected: lambda e: self._line(
                e, Message.of("journal-satellite-disconnected", device=e.device_id, room=e.room, reason=e.reason.value)
            ),
            SatelliteAudioConnected: lambda e: self._line(
                e, Message.of("journal-satellite-audio-connected", device=e.device_id, room=e.room)
            ),
            SatelliteAudioDisconnected: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-audio-disconnected", device=e.device_id, room=e.room, reason=e.reason.value
                ),
                tone=Tone.WARNING if e.reason is AudioEnd.UNREACHABLE else Tone.NORMAL,
            ),
            SatelliteWoke: lambda e: self._line(
                e,
                Message.of("journal-satellite-woke", device=e.device_id, room=e.room, by=e.by.value),
                detail_message=Message.of("journal-detail-wake-word", word=e.word, score=e.score)
                if e.word is not None and e.score is not None
                else None,
            ),
            SatelliteSlept: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-slept", device=e.device_id, room=e.room, reason=e.reason.value, turn=_yes(e.turn)
                ),
            ),
            SatelliteAnswersSet: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-answers", device=e.device_id, awaits=_yes(e.awaits), assistant=self.assistant
                ),
                people=[e.by],
            ),
            SatelliteWakeWord: lambda e: self._line(
                e,
                Message.of(
                    "journal-satellite-wake-word", device=e.device_id, room=e.room, word=e.word, engine=e.engine.value
                ),
                detail=e.error or "",
                tone=Tone.WARNING if e.error is not None else Tone.NORMAL,
            ),
            WakeWordSet: lambda e: self._line(
                e,
                Message.of("journal-wake-word-set", word=e.word),
                detail=", ".join(e.variants),
                people=[e.by],
            ),
            WakeModelAdded: lambda e: self._line(
                e, Message.of("journal-wake-model-added", word=e.word, format=e.format), people=[e.by]
            ),
            WakeModelRemoved: lambda e: self._line(e, Message.of("journal-wake-model-removed"), people=[e.by]),
            PersonDetected: lambda e: self._line(
                e,
                Message.of("journal-person-detected", count=e.count, device=e.device_id, room=e.room),
                detail_message=Message.of("journal-detail-confidence", confidence=e.confidence),
            ),
            AccountCreated: lambda e: self._line(
                e, Message.of("journal-account-created", login=e.login, role=e.role.value), people=[e.person]
            ),
            AccountRoleChanged: lambda e: self._account(
                e, e.account_id, "journal-account-role-changed", role=e.role.value
            ),
            AccountDisabled: lambda e: self._account(e, e.account_id, "journal-account-disabled", tone=Tone.WARNING),
            AccountEnabled: lambda e: self._account(e, e.account_id, "journal-account-enabled"),
            AccountPasswordChanged: lambda e: self._account(e, e.account_id, "journal-account-password-changed"),
            AccountLocaleChanged: lambda e: self._account(
                e,
                e.account_id,
                "journal-account-locale-changed",
                locale=e.locale or "",
                chosen=_yes(e.locale is not None),  # no: back to the household's language
            ),
            AccountInvited: lambda e: self._line(
                e,
                Message.of("journal-account-invited", role=e.role.value, **self._person(e.person)),
                people=[e.person],
            ),
            InvitationRevoked: lambda e: self._line(
                e, Message.of("journal-invitation-revoked", invitation=e.invitation_id)
            ),
            AccountLogin: self._login,
            PushSubscribed: lambda e: self._account(e, e.account_id, "journal-push-subscribed", device=e.label),
            PushUnsubscribed: lambda e: self._account(e, e.account_id, "journal-push-unsubscribed", device=e.label),
            PushExpired: lambda e: self._account(e, e.account_id, "journal-push-expired", device=e.label),
            PushSent: lambda e: self._account(
                e,
                e.account_id,
                "journal-push-sent",
                tone=Tone.NORMAL if e.reached else Tone.WARNING,
                reached=len(e.reached),
                failed=len(e.failed),
            ),
            SpeakerDeclared: lambda e: self._line(
                e,
                Message.of("journal-speaker-declared", person=self.name(e.person)),
                people=[e.person],
                channels=[e.address],
            ),
            VoiceEnrolled: lambda e: self._line(
                e,
                Message.of("journal-voice-enrolled", person=self.name(e.person)),
                people=[e.person],
            ),
            VoiceForgotten: lambda e: self._line(
                e,
                Message.of("journal-voice-forgotten", person=self.name(e.person), learned=_yes(e.learned_only)),
                people=[e.person],
            ),
            VoiceLearningChanged: lambda e: self._line(
                e,
                Message.of("journal-voice-learning", person=self.name(e.person), learning=_yes(e.learning)),
                people=[e.person],
            ),
            ConfirmationRequested: lambda e: self._line(
                e,
                Message.of("journal-confirmation-requested", person=self.name(e.person), tool=e.tool),
                people=[e.person],
                channels=[e.origin],
                tool=e.tool,
            ),
            ConfirmationAnswered: lambda e: self._line(
                e, Message.of("journal-confirmation-answered", approved=_yes(e.approved))
            ),
            ConfigChanged: self._config_changed,
            SecretChanged: lambda e: self._by(e, e.by, "journal-secret-changed", name=e.name, removed=_yes(e.removed)),
            RestartRequested: lambda e: self._by(e, e.by, "journal-system-restart-requested", tone=Tone.WARNING),
            UpdateRequested: lambda e: self._by(
                e, e.by, "journal-system-update-requested", running=e.running, target=e.target
            ),
            UpdateFailed: lambda e: self._line(
                e, Message.of("journal-system-update-failed", target=e.target), tone=Tone.WARNING
            ),
        }

    def describe(self, entry: Entry) -> Line:
        """Never raises: a stored event is always shown, at worst by its type (a bug in describing one
        entry must not hide the rest of the journal)."""
        at = datetime.fromisoformat(str(entry.record["at"]))
        try:
            event = entry.event()
        except ContractError:  # written by a plugin no longer installed, or by a newer version
            payload = entry.record.get("payload")
            fields = payload if isinstance(payload, dict) else {}
            return Line(at=at, kind=Kind.OTHER, message=unknown_message(entry.type, fields))
        try:
            describer = self._describers.get(type(event))
            if describer:
                return describer(event)
            return self._line(event, unknown_message(event.event_type, event.to_record()["payload"]))  # ty: ignore[invalid-argument-type]
        except Exception:
            log.exception("cannot describe journal entry %s (%s)", entry.position, entry.type)
            return Line(
                at=at,
                kind=self._categories.get(type(event), Kind.OTHER),
                message=Message.of("journal-other", type=entry.type),
                tone=Tone.WARNING,
            )

    def login(self, account_id: str | None) -> str:
        account = self.accounts.accounts.get(account_id or "") if self.accounts else None
        return account.login if account else str(account_id or "")

    def _place(self, path: str) -> dict[str, str]:
        """A memory's place as a person reads it: its shelf, and the person's name or the project's or topic's."""
        place = Place.parse(path)
        return {"shelf": place.shelf.value, "name": self.name(place.person) if place.person else place.label}

    def name(self, person: PersonId | None) -> str:
        if person is None:
            return ""
        try:
            return self.household.person(person).name
        except ContractError:
            return str(person)

    # -- the events that need more than one line --------------------------------------------------

    def _person(self, person: PersonId | None) -> dict[str, str]:
        return {"person": self.name(person), "known": _yes(person is not None)}

    def _user_turn(self, e: UserTurn) -> Line:
        return self._line(
            e,
            Message.of("journal-user-said", by=e.speaker.by.value, **self._person(e.person)),
            detail=e.text,
            people=[e.person],
            channels=[e.address],
            attachments=e.attachments,
        )

    def _tool_returned(self, e: ToolReturned) -> Line:
        key = "journal-tool-returned" if e.ok else "journal-tool-returned-failed"
        message = Message.of(key, tool=e.name, seconds=e.duration_s)
        tone = Tone.NORMAL if e.ok else Tone.WARNING
        return self._line(
            e,
            message,
            detail=e.output,
            tone=tone,
            tool=e.name,
            outcome=(e.ok, e.duration_s),
            attachments=_made(e.files),
        )

    def _tool_completed(self, e: ToolCompleted) -> Line:
        outcome = (e.ok, e.duration_s)
        if e.ok:
            message = Message.of("journal-tool-completed", tool=e.name, seconds=e.duration_s)
            return self._line(e, message, detail=e.output, tool=e.name, outcome=outcome, attachments=_made(e.files))
        message = Message.of("journal-tool-failed", tool=e.name)
        return self._line(e, message, detail=e.output, tone=Tone.WARNING, tool=e.name, outcome=outcome)

    def _considered(self, e: DeliveryConsidered) -> Line:
        way = {(True, True): "both", (True, False): "spoken", (False, True): "written"}.get(
            (e.spoken is not None, e.written is not None), "none"
        )
        plan = Message.of("journal-detail-plan", way=way, spoken=str(e.spoken or ""), written=str(e.written or ""))
        return self._line(
            e,
            Message("journal-delivery-considered", {**self._person(e.person), **subject(e.about)}),
            reason=e.reason,
            detail_message=plan,
            people=[e.person],
            channels=[e.spoken, e.written],
            tone=Tone.DECISION,
        )

    def _presence(self, e: PresenceChanged) -> Line:
        if e.home is False:
            where = "away"
        elif e.room:
            where = "room"
        elif e.home:
            where = "home"
        else:
            where = "unknown"
        message = Message.of("journal-presence-changed", person=self.name(e.person), where=where, room=e.room or "")
        return self._line(e, message, people=[e.person], room=e.room)

    def _capabilities(self, id: str, names: tuple[str, ...]) -> Message:
        labels = ", ".join(self.phrasebook.capability(n) for n in names)
        return Message.of(id, capabilities=labels, count=len(names))

    def _login(self, e: AccountLogin) -> Line:
        if e.succeeded:
            return self._account(e, e.account_id, "journal-login-succeeded")
        return self._account(
            e,
            e.account_id,
            "journal-login-failed",
            tone=Tone.WARNING,
            reason=e.reason,
            known=_yes(e.account_id is not None),
        )

    def _config_changed(self, e: ConfigChanged) -> Line:
        paths = Message.of("journal-detail-settings", paths=", ".join(e.changed_paths), count=len(e.changed_paths))
        line = self._by(e, e.by, "journal-config-changed", restored=_yes(e.restored is not None))
        return replace(line, detail_message=paths if e.changed_paths else None)

    def _by(self, event: Event, by: str, id: str, *, tone: Tone = Tone.NORMAL, **args: str) -> Line:
        """What a person did from the admin (`by` an account id), or someone from the command line."""
        cli = by == CLI
        return self._account(event, None if cli else by, id, tone=tone, via="cli" if cli else "admin", **args)

    def _account(
        self, event: Event, account_id: str | None, id: str, *, tone: Tone = Tone.NORMAL, **args: str | int
    ) -> Line:
        account = self.accounts.accounts.get(account_id or "") if self.accounts else None
        if account is not None and "role" not in args:
            args["role"] = account.role.value
        message = Message(id, {"login": self.login(account_id), **args})
        return self._line(event, message, people=[account.person if account else None], tone=tone)

    def _line(
        self,
        event: Event,
        message: Message,
        *,
        detail: str = "",
        detail_message: Message | None = None,
        reason: Message | None = None,
        people: Iterable[PersonId | None] = (),
        channels: Iterable[Address | None] = (),
        tone: Tone = Tone.NORMAL,
        room: str | None = None,
        tool: str | None = None,
        outcome: tuple[bool, float] | None = None,
        attachments: tuple[Attached, ...] = (),
    ) -> Line:
        if len(detail) > DETAIL_LIMIT:
            detail = shorten(detail, DETAIL_LIMIT)
        return Line(
            at=event.at,
            kind=self._categories.get(type(event), Kind.OTHER),
            message=message,
            detail=detail,
            detail_message=detail_message,
            reason=reason,
            people=frozenset(p for p in people if p),
            channels=frozenset(a.channel for a in channels if a),
            tone=tone,
            room=room or _room(event),
            tool=tool,
            outcome=outcome,
            attachments=attachments,
        )


def _made(files: tuple[FileRef, ...]) -> tuple[Attached, ...]:
    """What a tool made, shown with its call: whether or not the conversation could receive it."""
    return tuple(Attached(kind=AttachmentKind.of(f.blob.media_type), blob=f.blob, name=f.name) for f in files)
