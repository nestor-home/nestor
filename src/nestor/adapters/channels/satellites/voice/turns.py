"""When does the user's turn start and end, and when does their speech cut the assistant off?

Measured on recordings by the `turns` bench: Silero VAD detects speech and reports a pause after 0.3 s of silence,
Smart Turn v3 then decides whether the sentence is complete, and gives the turn anyway after 1.5 s of silence when it
judges it incomplete. Asked after 0.2 s, Smart Turn took a hesitation for an end and cut one sentence with pauses in
eight in two turns; after 0.3 s, none, for 0.1 s more before an answer. An acknowledgement ("mmh", "ouais", "yeah",
`acknowledgements.py`) while the assistant speaks does not cut it off; a real reply ("attends", "non", a question)
does. VAD alone cannot tell them apart: the first transcribed words, or speech that lasts, decide.

The answer does not wait for Smart Turn: at each pause with words heard, it starts on them (`AnticipatedTurnStop`, a
Pipecat speculation, as LiveKit's preemptive generation), held back until the turn ends with the same words, dropped
if the person speaks again, says more, or the turn does not end in time. It waits for the committed words, which come
0.19 s after the pause (the `replies` bench): the transcription's partial words, there before them, were wrong two
times in five, and answering them gained nothing for half again as many calls to the model.
"""

import asyncio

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
from pipecat.turns.types import ProcessFrameResult, UserTurnSpeculation
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy
from pipecat.turns.user_stop import NormalizedMatch, TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.string import TextPartForConcatenation, concatenate_aggregated_text

from nestor.adapters.channels.satellites.settings import TurnSettings
from nestor.adapters.channels.satellites.voice.listener import VoiceFollowedFrame, VoiceToldFrame
from nestor.adapters.channels.satellites.voice.waking import loop_now
from nestor.modules.channels.acknowledgements import is_acknowledgement


class BackchannelAwareStart(BaseUserTurnStartStrategy):
    """Starts the user's turn, and so cuts the assistant off, only for a real reply from the person it follows.

    - Assistant silent: the turn starts on voice activity, without waiting for a transcription.
    - Assistant speaking: it waits for a word that is not an acknowledgement, or for `long_speech_s`
      of continuous speech; an acknowledgement that ends is forgotten so it does not leak into the
      next message.
    - While a voice is followed (`VoiceFollowedFrame`), speech outside a turn starts nothing until its voice is told
      (`VoiceToldFrame`): another voice's opens no turn, cuts nothing, and its words are dropped; any other goes on as
      above, as if it had just been heard.
    """

    def __init__(self, *, long_speech_s: float = 1.2) -> None:
        super().__init__()
        self._long_speech_s = long_speech_s
        self._bot_speaking = False
        self._in_turn = False
        self._following = False
        self._speech_from: float | None = None  # when the speech being heard started, on the loop's clock
        self._timer: asyncio.Task[None] | None = None
        self._held = False  # speech whose voice is being told
        self._worded = False  # a real reply was heard in it meanwhile
        self._other: bool | None = None  # whether the last speech outside a turn was another voice's, once told

    async def handle_user_turn_started(self) -> None:
        self._in_turn = True
        self._cancel_timer()

    async def handle_user_turn_stopped(self) -> None:
        self._in_turn, self._other = False, None

    async def cleanup(self) -> None:
        self._cancel_timer()
        await super().cleanup()

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, VoiceFollowedFrame):
            self._following, self._held, self._other = frame.following, False, None
        elif isinstance(frame, VoiceToldFrame):
            return await self._told(frame.other)
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._cancel_timer()
            self._speech_from = loop_now()
            if self._holds():
                if not self._held:  # not already held on its first words
                    self._held, self._worded, self._other = True, False, None
                return ProcessFrameResult.CONTINUE
            if not self._bot_speaking:
                await self.report_user_turn_started()
                return ProcessFrameResult.STOP
            self._timer = asyncio.create_task(self._interrupt_if_long(self._long_speech_s))
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speech_from = None
            self._cancel_timer()
        elif isinstance(frame, InterimTranscriptionFrame | TranscriptionFrame):
            if self._other and not self._in_turn:
                if isinstance(frame, TranscriptionFrame):
                    await self.trigger_reset_aggregation()
                return ProcessFrameResult.CONTINUE
            heard = frame.text.strip()
            if heard and not (self._bot_speaking and is_acknowledgement(heard)):
                if self._held or (self._other is None and self._holds()):  # its voice is not told yet
                    self._held = self._worded = True
                    return ProcessFrameResult.CONTINUE
                # Words while silent (very short speech, late VAD) or a real reply over the assistant.
                await self.report_user_turn_started()
                return ProcessFrameResult.STOP
            if self._bot_speaking and isinstance(frame, TranscriptionFrame):
                await self.trigger_reset_aggregation()
        return ProcessFrameResult.CONTINUE

    def _holds(self) -> bool:
        """Whether speech heard now waits for its voice to be told."""
        return self._following and not self._in_turn

    async def _told(self, other: bool) -> ProcessFrameResult:
        held, self._held, self._other = self._held, False, other
        if not held:
            return ProcessFrameResult.CONTINUE
        if other:
            await self.trigger_reset_aggregation()  # what it said so far
        elif not self._bot_speaking or self._worded:
            await self.report_user_turn_started()
            return ProcessFrameResult.STOP
        elif self._speech_from is not None:  # still speaking over the assistant: for as long as it would have to
            self._timer = asyncio.create_task(
                self._interrupt_if_long(self._speech_from + self._long_speech_s - loop_now())
            )
        return ProcessFrameResult.CONTINUE

    async def _interrupt_if_long(self, after_s: float) -> None:
        await asyncio.sleep(after_s)
        self._timer = None
        await self.report_user_turn_started()

    def _cancel_timer(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()


class AnticipatedTurnStop(TurnAnalyzerUserTurnStopStrategy):
    """Smart Turn ends the turn, but the answer starts at the pause before it decides.

    At each pause with words heard in the turn, it starts a speculation on them: the user aggregator sends a
    speculative `LLMContextFrame` with the turn so far, which the assistant answers provisionally. The turn's end
    confirms it when no other words came meanwhile (`NormalizedMatch`, as Pipecat's eager end of turn): no second
    inference runs. Speech again, more words, or no end within `timeout_s` withdraw it
    (`UserTurnResponseCancelFrame`); a turn that ends on other words is answered as usual.
    """

    def __init__(self, *, turn_analyzer: BaseTurnAnalyzer, timeout_s: float) -> None:
        super().__init__(turn_analyzer=turn_analyzer)
        self._timeout_s = timeout_s
        self._match = NormalizedMatch()
        self._in_turn = False
        self._paused = False  # speech stopped since it last started in this turn
        self._transcribed = False  # and the speech since then was transcribed: the words are the turn's so far
        self._parts: list[TextPartForConcatenation] = []  # what was transcribed in this turn
        self._speculated: str | None = None  # the words of the speculation in flight
        self._timer: asyncio.Task[None] | None = None

    async def handle_user_turn_started(self) -> None:
        await super().handle_user_turn_started()
        self._in_turn = True

    async def handle_user_turn_stopped(self) -> None:
        self._in_turn = False
        await super().handle_user_turn_stopped()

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
            await self._withdraw()  # speaking again: the turn was not over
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


def user_turns(settings: TurnSettings) -> LLMUserAggregator:
    """The Pipecat user aggregator: it pushes a speculative `LLMContextFrame` at each pause of a turn (unless the
    settings say not to anticipate), and one per finished turn that no speculation answered; it broadcasts an
    interruption when a turn starts."""
    analyzer = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=settings.incomplete_stop_s))
    stop = (
        AnticipatedTurnStop(turn_analyzer=analyzer, timeout_s=settings.speculation_s)
        if settings.anticipate
        else TurnAnalyzerUserTurnStopStrategy(turn_analyzer=analyzer)
    )
    return LLMUserAggregator(
        LLMContext(),
        params=LLMUserAggregatorParams(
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
