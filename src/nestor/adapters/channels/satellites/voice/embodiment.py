"""Drives a `Body` from the conversation, at the pace of the audio actually played.

Text comes back out of the transport output only when it is played (the synthesis's word
timestamps, or the sentence once its audio is out): a `[laughs]` animates the body when the laugh
is heard, not when the agent writes it. Behaviour follows the turns and the wake cycle: listening once the device
wakes and while the user speaks, thinking until the answer starts, speaking, listening again when the answer asks
something, and idle while the device sleeps.
"""

import re
from dataclasses import dataclass

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterruptionFrame,
    SystemFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from nestor.modules.behavior import Behavior, Body, Expression

# The expression tags the ElevenLabs v3/v4 voices perform, and the intent each one stands for.
VOICE_TAGS = {
    "laughs": Expression.JOY,
    "sighs": Expression.SIGH,
    "thoughtful": Expression.THOUGHTFUL,
    "whispers": Expression.WHISPER,
    "excited": Expression.EXCITED,
    "clears throat": Expression.AHEM,
}
_TAG = re.compile(r"\[([a-z ]+)\]")
_CLOSING = " \t\n\u00a0\"'\u00bb\u201d\u2019)]"  # what may close a sentence after its last mark
_QUESTION_MARKS = ("?", "\uff1f", "\u061f", "\u037e")  # Latin, full-width, Arabic, Greek


@dataclass
class WakeFrame(SystemFrame):
    """The device listens (again), or sleeps (`voice.waking`)."""

    awake: bool


def expressions_in(text: str) -> list[Expression]:
    found = (" ".join(tag.split()) for tag in _TAG.findall(text.lower()))
    return [VOICE_TAGS[tag] for tag in found if tag in VOICE_TAGS]


def words_in(text: str) -> int:
    return len(_TAG.sub(" ", text).split())


def asks(text: str) -> bool:
    """Whether what was said ends with a question, whatever closes it (quotes, brackets, a voice tag)."""
    return _TAG.sub(" ", text.lower()).rstrip(_CLOSING).endswith(_QUESTION_MARKS)


class Embodiment(BaseObserver):
    """`output` is the transport output, behind which text means "just played"."""

    def __init__(self, body: Body, output: FrameProcessor) -> None:
        super().__init__()
        self._body = body
        self._output = output
        self._user_speaking = False
        self._awake = False
        self._partial = ""  # a tag split by word timestamps: "[clears" then "throat]"

    async def on_push_frame(self, data: FramePushed) -> None:
        frame = data.frame
        if isinstance(frame, TTSTextFrame):
            if data.source is self._output and data.direction is FrameDirection.DOWNSTREAM:
                self._played(frame.text)
            return
        if not data.first_push:
            return
        if isinstance(frame, WakeFrame):
            self._awake = frame.awake
            self._user_speaking = self._user_speaking and frame.awake
            self._body.set_behavior(Behavior.LISTENING if frame.awake else Behavior.IDLE)
        elif isinstance(frame, UserStartedSpeakingFrame | UserStoppedSpeakingFrame) and not self._awake:
            return  # a turn heard as the device fell asleep is said to nobody
        elif isinstance(frame, UserStartedSpeakingFrame | InterruptionFrame):
            self._user_speaking = True
            self._partial = ""
            self._body.set_behavior(Behavior.LISTENING)
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self._user_speaking = False
            self._body.set_behavior(Behavior.THINKING)
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._body.set_behavior(Behavior.SPEAKING)
        elif isinstance(frame, BotStoppedSpeakingFrame) and not (self._user_speaking or self._awake):
            self._body.set_behavior(Behavior.IDLE)  # awake, the wake cycle says what comes next

    def _played(self, text: str) -> None:
        text = self._partial + text
        if text.count("[") > text.count("]"):
            self._partial = text + " "
            return
        self._partial = ""
        for expression in expressions_in(text):
            self._body.express(expression)
        for _ in range(words_in(text)):
            self._body.beat()
