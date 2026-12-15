"""Conversation: turns, replies and fallbacks, shared by every channel.

Every channel, realtime voice included, reaches the same assistant through `nestor.modules.channels`: voice and
messaging share one assistant and one memory.
"""

from nestor.modules.conversation.attachments import Attachments
from nestor.modules.conversation.compaction import Compaction
from nestor.modules.conversation.conversations import Conversations
from nestor.modules.conversation.events import (
    AnswerAttached,
    AnswerCut,
    AnswerFailed,
    AnswerWithheld,
    AssistantTurn,
    ConversationCompacted,
    ConversationTitled,
    HandledAtHome,
    NotificationTurn,
    PassedByHome,
    SpeakerDeclared,
    UserTurn,
)
from nestor.modules.conversation.mentions import Mentions
from nestor.modules.conversation.notes import RunningNotes
from nestor.modules.conversation.persona import Instructions, Persona
from nestor.modules.conversation.ports import (
    ContextProvider,
    DocumentReader,
    Layer,
    LocalCommands,
    MentionSource,
    Sections,
    TurnContext,
    WhoIsHome,
)
from nestor.modules.conversation.service import (
    Agent,
    AgentSettings,
    Draft,
    LiveReplies,
    ModelChoice,
    Silence,
)
from nestor.modules.conversation.speakers import Speakers
from nestor.modules.conversation.titles import ConversationTitles
from nestor.modules.conversation.transcript import transcript
from nestor.modules.conversation.types import (
    SILENT,
    About,
    Attached,
    Elsewhere,
    Handled,
    LocalAnswer,
    Mentioned,
    MentionKind,
    Notification,
    Passed,
    Recognised,
    ReplyPhase,
    Situation,
    Source,
)

__all__ = [
    "SILENT",
    "About",
    "Agent",
    "AgentSettings",
    "AnswerAttached",
    "AnswerCut",
    "AnswerFailed",
    "AnswerWithheld",
    "AssistantTurn",
    "Attached",
    "Attachments",
    "Compaction",
    "ContextProvider",
    "ConversationCompacted",
    "ConversationTitled",
    "ConversationTitles",
    "Conversations",
    "DocumentReader",
    "Draft",
    "Elsewhere",
    "Handled",
    "HandledAtHome",
    "Instructions",
    "Layer",
    "LiveReplies",
    "LocalAnswer",
    "LocalCommands",
    "MentionKind",
    "MentionSource",
    "Mentioned",
    "Mentions",
    "ModelChoice",
    "Notification",
    "NotificationTurn",
    "Passed",
    "PassedByHome",
    "Persona",
    "Recognised",
    "ReplyPhase",
    "RunningNotes",
    "Sections",
    "Silence",
    "Situation",
    "Source",
    "SpeakerDeclared",
    "Speakers",
    "TurnContext",
    "UserTurn",
    "WhoIsHome",
    "transcript",
]
