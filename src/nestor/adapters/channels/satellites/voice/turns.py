"""When does the user's turn start and end, and when may their speech cut the assistant off?

Measured on recordings by the `turns` bench: Silero VAD detects speech and reports a pause after 0.3 s of silence,
Smart Turn v3 then decides whether the sentence is complete, and gives the turn anyway after 1.5 s of silence when it
judges it incomplete. Asked after 0.2 s, Smart Turn took a hesitation for an end and cut one sentence with pauses in
eight in two turns; after 0.3 s, none, for 0.1 s more before an answer. An acknowledgement ("mmh", "ouais", "yeah",
`acknowledgements.py`) while the assistant speaks does not cut it off; a real reply ("attends", "non", a question)
does. VAD alone cannot tell them apart: the first transcribed words, or speech that lasts, decide.

The answer does not wait for Smart Turn: at each pause with words heard, it starts on them (`AnticipatedTurnStop`, a
Pipecat speculation, as LiveKit's preemptive generation), held back until the turn ends with the same words, withdrawn
if someone speaks again, says more, or the turn does not end in time. It waits for the committed words, which come
0.19 s after the pause (the `replies` bench): the transcription's partial words, there before them, were wrong two
times in five, and answering them gained nothing for half again as many calls to the model.

A sentence Smart Turn judges complete at a pause closes its turn there, though its committed words come a little later:
speech that starts meanwhile, anyone's, waits for them (`UserTurns`), then opens a turn of its own. After a pause in a
sentence left unfinished, speech goes on with the turn, anyone's: for `unfinished_s` at most, since a television never
stops. The turn then ends on the words it has, as at a pause, and what is being said opens another. A turn only says
when someone speaks: what it does to an answer on its way is the bridge's to decide (`bridge.py`), so it never
interrupts the pipeline by itself.

A device falling asleep (`WakeFrame`) ends the turn open, and no turn opens until it wakes: what was heard is said to
nobody, so none of it reaches the first turn of the next wake.
"""

import asyncio
import math
from collections import deque

from pipecat.audio.turn.base_turn_analyzer import BaseTurnAnalyzer
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    TranscriptionFinalizedFrame,
    TranscriptionFrame,
    UserTurnResponseCancelFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator, LLMUserAggregatorParams
from pipecat.processors.frame_processor import FrameDirection
from pipecat.turns.types import ProcessFrameResult, UserTurnSpeculation
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy
from pipecat.turns.user_stop import NormalizedMatch, TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.string import TextPartForConcatenation, concatenate_aggregated_text

from nestor.adapters.channels.satellites.settings import TurnSettings
from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame
from nestor.modules.channels.acknowledgements import is_acknowledgement

# how long after the pause that closes a sentence its words are waited for, out of reach of the next speech: they came
# 0.19 s after it, and a sound that was no speech gives none
WORDS_S = 1.0


class BackchannelAwareStart(BaseUserTurnStartStrategy):
    """Starts the user's turn, which cuts the assistant off while it is heard, only for a real reply.

    - Assistant silent: the turn starts on voice activity, without waiting for a transcription.
    - Assistant speaking: it waits for a word that is not an acknowledgement, or for `long_speech_s`
      of continuous speech; an acknowledgement that ends is forgotten so it does not leak into the
      next message.
    - Device asleep: no turn starts, and the words heard before are forgotten.
    """

    def __init__(self, *, long_speech_s: float = 1.2) -> None:
        super().__init__(enable_interruptions=False)
        self._long_speech_s = long_speech_s
        self._bot_speaking = False
        self._asleep = False
        self._speech = False  # voice activity since its last stop, asleep or not
        self._timer: asyncio.Task[None] | None = None

    async def handle_user_turn_started(self) -> None:
        self._cancel_timer()

    async def cleanup(self) -> None:
        self._cancel_timer()
        await super().cleanup()

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        if isinstance(frame, BotStartedSpeakingFrame | BotStoppedSpeakingFrame):
            self._bot_speaking = isinstance(frame, BotStartedSpeakingFrame)
        elif isinstance(frame, VADUserStartedSpeakingFrame | VADUserStoppedSpeakingFrame):
            self._speech = isinstance(frame, VADUserStartedSpeakingFrame)
        woke = isinstance(frame, WakeFrame) and frame.awake and self._asleep
        if isinstance(frame, WakeFrame):
            self._asleep = not frame.awake
        if self._asleep:
            self._cancel_timer()
            if isinstance(frame, WakeFrame | TranscriptionFrame):
                await self.trigger_reset_aggregation()
            return ProcessFrameResult.CONTINUE
        if isinstance(frame, VADUserStartedSpeakingFrame) or (woke and self._speech):
            # someone speaks; on the wake, the audio may have passed the gate before it reached here
            if not self._bot_speaking:
                await self.report_user_turn_started()
                return ProcessFrameResult.STOP
            self._cancel_timer()
            self._timer = asyncio.create_task(self._interrupt_if_long())
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._cancel_timer()
        elif isinstance(frame, InterimTranscriptionFrame | TranscriptionFrame):
            heard = frame.text.strip()
            if heard and not (self._bot_speaking and is_acknowledgement(heard)):
                # Words while silent (very short speech, late VAD) or a real reply over the assistant.
                await self.report_user_turn_started()
                return ProcessFrameResult.STOP
            if self._bot_speaking and isinstance(frame, TranscriptionFrame):
                await self.trigger_reset_aggregation()
        return ProcessFrameResult.CONTINUE

    async def _interrupt_if_long(self) -> None:
        await asyncio.sleep(self._long_speech_s)
        self._timer = None
        await self.report_user_turn_started()

    def _cancel_timer(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()


class TurnStop(TurnAnalyzerUserTurnStopStrategy):
    """Smart Turn ends the turn, and so does the device falling asleep. One left unfinished at a pause is `overdue`
    once `unfinished_s` passed without another: it ends there, whatever Smart Turn says. Each hesitation starts the
    wait again, so that a long dictation is heard whole."""

    def __init__(self, *, turn_analyzer: BaseTurnAnalyzer, unfinished_s: float) -> None:
        super().__init__(turn_analyzer=turn_analyzer)
        self._unfinished_s = unfinished_s
        self._ends_by = math.inf  # on the loop's clock, once left unfinished
        self._in_turn = False
        self._paused_at = -math.inf  # the turn's last pause, on the loop's clock

    @property
    def closing(self) -> bool:
        """Smart Turn judged the turn complete at its last pause, and the words said before it may still come."""
        awaited = self._in_turn and self._turn_complete and not self._transcript_finalized
        return awaited and asyncio.get_running_loop().time() < self._paused_at + WORDS_S

    @property
    def overdue(self) -> bool:
        return self._in_turn and asyncio.get_running_loop().time() >= self._ends_by

    async def handle_user_turn_started(self) -> None:
        await super().handle_user_turn_started()
        self._in_turn, self._ends_by = True, math.inf

    async def handle_user_turn_stopped(self) -> None:
        self._in_turn = False
        await super().handle_user_turn_stopped()

    async def process_frame(self, frame: Frame) -> ProcessFrameResult | None:
        if isinstance(frame, VADUserStoppedSpeakingFrame):
            self._paused_at = asyncio.get_running_loop().time()
        result = await super().process_frame(frame)
        if isinstance(frame, VADUserStoppedSpeakingFrame) and self._in_turn:
            if self.overdue:
                self._ends_by = math.inf
                await self.report_user_turn_stopped()
            elif not self._turn_complete:
                self._ends_by = self._paused_at + self._unfinished_s
        if isinstance(frame, WakeFrame) and not frame.awake:
            await self.report_user_turn_stopped()
        return result


class AnticipatedTurnStop(TurnStop):
    """Smart Turn ends the turn, but the answer starts at the pause before it decides.

    At each pause with words heard in the turn, it starts a speculation on them: the user aggregator sends a
    speculative `LLMContextFrame` with the turn so far, which the assistant answers provisionally. The turn's end
    confirms it when no other words came meanwhile (`NormalizedMatch`, as Pipecat's eager end of turn): no second
    inference runs. Speech again, more words, or no end within `timeout_s` withdraw it
    (`UserTurnResponseCancelFrame`); a turn that ends on other words is answered as usual.
    """

    def __init__(self, *, turn_analyzer: BaseTurnAnalyzer, unfinished_s: float, timeout_s: float) -> None:
        super().__init__(turn_analyzer=turn_analyzer, unfinished_s=unfinished_s)
        self._timeout_s = timeout_s
        self._match = NormalizedMatch()
        self._paused = False  # the turn is at a pause
        self._transcribed = False  # the speech before the pause was transcribed: the words are the turn's so far
        self._parts: list[TextPartForConcatenation] = []  # what was transcribed in this turn
        self._speculated: str | None = None  # the words of the speculation in flight
        self._timer: asyncio.Task[None] | None = None

    async def cleanup(self) -> None:
        await self._take()
        await super().cleanup()

    async def _reset(self) -> None:
        self._parts, self._paused, self._transcribed = [], False, False
        await super()._reset()
        await self._withdraw()  # a turn that ended unresolved (the stop watchdog, the session's end)

    async def _discard_pending_end_of_turn(self) -> None:
        # Pipecat forgets the transcript when speech starts again, so a turn whose last speech brought no words (a
        # cough) would wait for the stop watchdog. The turn's words still answer it: the speech since is covered by
        # its own finalization, which Pipecat still waits for.
        await super()._discard_pending_end_of_turn()
        self._text = concatenate_aggregated_text(self._parts)

    async def process_frame(self, frame: Frame) -> None:
        if isinstance(frame, TranscriptionFrame):  # before the turn may end on it: the confirmation reads it
            self._parts.append(TextPartForConcatenation(frame.text, frame.includes_inter_frame_spaces))
        await super().process_frame(frame)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._paused = self._transcribed = False
            await self._take()  # speaking again: the turn was not over, and the turn itself withdrew the answer
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._paused = True
            await self._speculate()
        elif isinstance(frame, TranscriptionFrame | TranscriptionFinalizedFrame):
            self._transcribed = True
            await self._speculate()
        elif isinstance(frame, UserTurnResponseCancelFrame):
            await self._take()  # withdrawn (by this strategy, or the turn): nothing more to withdraw

    async def report_user_turn_stopped(
        self, *, enable_user_speaking_frames: bool | None = None, confirms_speculation: bool = False
    ) -> None:
        speculated = await self._take()
        if speculated is not None:
            confirms_speculation = self._match.matches(speculated, concatenate_aggregated_text(self._parts))
            if not confirms_speculation:
                await self.cancel_user_turn_speculation()  # first: the turn's own answer follows
        await super().report_user_turn_stopped(
            enable_user_speaking_frames=enable_user_speaking_frames, confirms_speculation=confirms_speculation
        )

    async def _speculate(self) -> None:
        """Answer the words heard so far, at a pause in the turn once its speech is transcribed; again when more
        come."""
        words = concatenate_aggregated_text(self._parts)
        if not (self._in_turn and self._paused and self._transcribed and words.strip()) or words == self._speculated:
            return
        await self._withdraw()
        self._speculated = words
        self._timer = self.task_manager.create_task(self._expire(), f"{self}::expire")
        # the aggregator answers the turn's words it holds, which are these: nothing to add to them
        await self.start_user_turn_speculation(UserTurnSpeculation(text=""))

    async def _expire(self) -> None:
        await asyncio.sleep(self._timeout_s)
        await self._withdraw()

    async def _withdraw(self) -> None:
        if await self._take() is not None:
            await self.cancel_user_turn_speculation()

    async def _take(self) -> str | None:
        """The speculation in flight, its clock stopped: the only way out, so no timer withdraws it twice."""
        speculated, self._speculated = self._speculated, None
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            await self.task_manager.cancel_task(timer)
        return speculated


class UserTurns(LLMUserAggregator):
    """Pipecat's user aggregator, where a turn judged complete waits for its words out of reach of the next speech.

    What starts once `stop` is `closing` is held back from the turn, in order, until the turn ended or its words are
    known to hold nothing more, `WORDS_S` after its pause at most; the transcription, which hears the voice activity
    upstream, never waits. Words that come meanwhile are the turn's: the next speech is only transcribed after them.

    A turn `overdue` while someone speaks is given the pause that ends it: Pipecat ends none during speech."""

    def __init__(self, stop: TurnStop, params: LLMUserAggregatorParams) -> None:
        super().__init__(LLMContext(), params=params)
        self._stop_strategy = stop
        self._held: deque[VADUserStartedSpeakingFrame | VADUserStoppedSpeakingFrame] = deque()
        self._giving_back = False  # one at a time: what comes meanwhile waits behind

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, VADUserStartedSpeakingFrame | VADUserStoppedSpeakingFrame) and (
            self._held or self._giving_back or self._waits_for_the_turn(frame)
        ):
            self._held.append(frame)
        else:
            await super().process_frame(frame, direction)
        if self._stop_strategy.overdue:
            await super().process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await self._give_back()

    def _waits_for_the_turn(self, frame: Frame) -> bool:
        return isinstance(frame, VADUserStartedSpeakingFrame) and self._stop_strategy.closing

    async def _give_back(self) -> None:
        """Let what was held go on once the turn no longer waits; the audio, which never stops, brings it here."""
        if self._giving_back:
            return
        self._giving_back = True
        try:
            while self._held and not self._waits_for_the_turn(self._held[0]):
                await super().process_frame(self._held.popleft(), FrameDirection.DOWNSTREAM)
        finally:
            self._giving_back = False


def user_turns(settings: TurnSettings) -> UserTurns:
    """The user aggregator: it pushes a speculative `LLMContextFrame` at each pause of a turn (unless the settings say
    not to anticipate), and one per finished turn that no speculation answered."""
    analyzer = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=settings.incomplete_stop_s))
    stop = (
        AnticipatedTurnStop(
            turn_analyzer=analyzer, unfinished_s=settings.unfinished_s, timeout_s=settings.speculation_s
        )
        if settings.anticipate
        else TurnStop(turn_analyzer=analyzer, unfinished_s=settings.unfinished_s)
    )
    return UserTurns(
        stop,
        LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(
                params=VADParams(start_secs=settings.vad_start_s, stop_secs=settings.vad_stop_s)
            ),
            user_turn_strategies=UserTurnStrategies(
                start=[BackchannelAwareStart(long_speech_s=settings.long_speech_s)], stop=[stop]
            ),
            user_turn_stop_timeout=settings.stop_timeout_s,
            # A turn without transcript has nothing to send to the assistant.
            empty_user_turn=None,
        ),
    )
