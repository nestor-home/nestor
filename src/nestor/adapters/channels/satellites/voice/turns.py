"""When does the user's turn start and end, and when does their speech cut the assistant off?

Measured on recordings by the `turns` bench: Silero VAD detects speech and reports a pause after 0.3 s
of silence, Smart Turn v3 then decides whether the sentence is complete, and gives the turn anyway after 1.5 s of
silence when it judges it incomplete. Asked after 0.2 s, Smart Turn took a hesitation for an end and cut one sentence
with pauses in eight in two turns; after 0.3 s, none, for 0.1 s more before an answer. An acknowledgement ("mmh",
"ouais", "yeah", `acknowledgements.py`) while the assistant speaks does not cut it off; a real reply ("attends",
"non", a question) does. VAD alone cannot tell them apart: the first transcribed words, or speech that lasts, decide.

The answer does not wait for Smart Turn nor for the committed transcription: at each pause with words heard, partial
ones included, it starts on them (`AnticipatedTurnStop`, a Pipecat speculation, as LiveKit's preemptive generation),
held back until the turn ends with the same words, dropped if the person speaks again, says more, the committed words
differ, or the turn does not end in time. Measured by the `replies` bench: the committed words come about 0.5 s after
the pause, and the turn's end waits for them; an answer started on them only would start with it.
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
from nestor.modules.channels.acknowledgements import is_acknowledgement


class BackchannelAwareStart(BaseUserTurnStartStrategy):
    """Starts the user's turn, and so cuts the assistant off, only for a real reply.

    - Assistant silent: the turn starts on voice activity, without waiting for a transcription.
    - Assistant speaking: it waits for a word that is not an acknowledgement, or for `long_speech_s`
      of continuous speech; an acknowledgement that ends is forgotten so it does not leak into the
      next message.
    """

    def __init__(self, *, long_speech_s: float = 1.2) -> None:
        super().__init__()
        self._long_speech_s = long_speech_s
        self._bot_speaking = False
        self._timer: asyncio.Task[None] | None = None

    async def handle_user_turn_started(self) -> None:
        self._cancel_timer()

    async def cleanup(self) -> None:
        self._cancel_timer()
        await super().cleanup()

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, VADUserStartedSpeakingFrame):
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


class AnticipatedTurnStop(TurnAnalyzerUserTurnStopStrategy):
    """Smart Turn ends the turn, but the answer starts at the pause before it decides.

    At each pause with words heard in the turn, it starts a speculation on them: the words committed so far, and what
    the transcription heard since (`InterimTranscriptionFrame`, the speculation's text). The user aggregator sends a
    speculative `LLMContextFrame` with them, which the assistant answers provisionally. The committed words that differ
    only in formatting keep it (`NormalizedMatch`, as Pipecat's eager end of turn), and the turn's end confirms it: no
    second inference runs. Speech again, other words, or no end within `timeout_s` withdraw it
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
        self._heard = ""  # what the transcription heard since its last committed words, not committed yet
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
        self._parts, self._heard, self._paused, self._transcribed = [], "", False, False
        await super()._reset()
        await self._withdraw()  # a turn that ended unresolved (the stop watchdog, the session's end)

    async def process_frame(self, frame: Frame) -> None:
        if isinstance(frame, TranscriptionFrame):  # before the turn may end on it: the confirmation reads it
            self._parts.append(TextPartForConcatenation(frame.text, frame.includes_inter_frame_spaces))
            self._heard = ""
        elif isinstance(frame, InterimTranscriptionFrame):
            self._heard = frame.text
        await super().process_frame(frame)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._paused = self._transcribed = False
            await self._withdraw()  # speaking again: the turn was not over
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._paused = True
            await self._speculate()
        elif isinstance(frame, TranscriptionFrame | InterimTranscriptionFrame | TranscriptionFinalizedFrame):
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
        """Answer the words heard so far, at a pause in the turn once its speech is transcribed; again when other words
        come."""
        heard = TextPartForConcatenation(self._heard, includes_inter_part_spaces=False)
        words = concatenate_aggregated_text([*self._parts, heard])
        if not (self._in_turn and self._paused and self._transcribed and words.strip()):
            return
        if self._speculated is not None and self._match.matches(self._speculated, words):
            return  # the same words, committed or formatted otherwise
        await self._withdraw()
        self._speculated = words
        self._timer = self.task_manager.create_task(self._expire(), f"{self}::expire")
        # the aggregator answers the committed words it holds, then the speculation's text
        await self.start_user_turn_speculation(UserTurnSpeculation(text=self._heard))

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
