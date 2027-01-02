import asyncio
from collections.abc import Sequence

from pipecat.audio.turn.base_turn_analyzer import BaseTurnAnalyzer, BaseTurnParams, EndOfTurnState
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    LLMContextFrame,
    LLMContextUserTurnFrame,
    STTMetadataFrame,
    TranscriptionFinalizedFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    UserTurnResponseCancelFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import MetricsData
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame
from nestor.adapters.channels.satellites.voice.turns import AnticipatedTurnStop, BackchannelAwareStart, UserTurns


class Strategy:
    """A start strategy and what it decided."""

    def __init__(self, *, long_speech_s: float = 1.2) -> None:
        self.strategy = BackchannelAwareStart(long_speech_s=long_speech_s)
        self.turns = 0
        self.resets = 0
        self.strategy.add_event_handler("on_user_turn_started", self._started)
        self.strategy.add_event_handler("on_reset_aggregation", self._reset)

    async def feed(self, *frames: Frame) -> None:
        for frame in frames:
            await self.strategy.process_frame(frame)

    async def _started(self, *_: object) -> None:
        self.turns += 1

    async def _reset(self, *_: object) -> None:
        self.resets += 1


def _words(text: str) -> TranscriptionFrame:
    return TranscriptionFrame(text, "user", "2026-10-30T12:00:00")


async def test_while_the_assistant_is_silent_voice_activity_starts_the_turn_at_once() -> None:
    probe = Strategy()
    await probe.feed(VADUserStartedSpeakingFrame())
    assert probe.turns == 1


async def test_while_the_assistant_is_silent_words_start_the_turn_even_without_voice_activity() -> None:
    probe = Strategy()
    await probe.feed(InterimTranscriptionFrame("Mmh", "user", "2026-10-30T12:00:00"))
    assert probe.turns == 1


async def test_the_assistant_stopping_while_the_device_sleeps_is_known_at_the_wake() -> None:
    probe = Strategy()
    await probe.feed(
        BotStartedSpeakingFrame(), WakeFrame(awake=False), BotStoppedSpeakingFrame(), WakeFrame(awake=True)
    )
    await probe.feed(VADUserStartedSpeakingFrame())
    assert probe.turns == 1


async def test_speech_that_passed_the_gate_just_before_the_wake_reached_here_starts_the_turn() -> None:
    probe = Strategy()
    await probe.feed(WakeFrame(awake=False), VADUserStartedSpeakingFrame(), WakeFrame(awake=True))
    assert probe.turns == 1


async def test_an_acknowledgement_over_the_assistant_is_ignored_and_forgotten() -> None:
    probe = Strategy()
    await probe.feed(
        BotStartedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),
        InterimTranscriptionFrame("Mmh", "user", "2026-10-30T12:00:00"),
        _words("Mmh."),
        VADUserStoppedSpeakingFrame(),
    )
    assert (probe.turns, probe.resets) == (0, 1)


async def test_a_real_word_over_the_assistant_starts_the_turn() -> None:
    probe = Strategy()
    await probe.feed(BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame(), _words("Attends"))
    assert probe.turns == 1


async def test_long_speech_over_the_assistant_starts_the_turn_even_without_words() -> None:
    probe = Strategy(long_speech_s=0.05)
    await probe.feed(BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame())
    await asyncio.sleep(0.1)
    assert probe.turns == 1


async def test_short_speech_over_the_assistant_does_not_start_the_turn() -> None:
    probe = Strategy(long_speech_s=0.05)
    await probe.feed(BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame())
    await asyncio.sleep(0.1)
    await probe.strategy.cleanup()
    assert probe.turns == 0


async def test_once_the_assistant_stopped_speaking_voice_activity_starts_the_turn_again() -> None:
    probe = Strategy()
    await probe.feed(BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), VADUserStartedSpeakingFrame())
    assert probe.turns == 1


class Analyzer(BaseTurnAnalyzer):
    """Smart Turn as the test decides: a pause is `at_a_pause`, incomplete by default; the next audio after it completes
    the turn."""

    def __init__(self, at_a_pause: EndOfTurnState = EndOfTurnState.INCOMPLETE) -> None:
        super().__init__()
        self._at_a_pause = at_a_pause

    @property
    def speech_triggered(self) -> bool:
        return False

    @property
    def params(self) -> BaseTurnParams:
        return BaseTurnParams()

    def append_audio(self, buffer: bytes, is_speech: bool) -> EndOfTurnState:
        return EndOfTurnState.INCOMPLETE if is_speech else EndOfTurnState.COMPLETE

    async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, MetricsData | None]:
        return self._at_a_pause, None

    def clear(self) -> None: ...


SILENCE = InputAudioRawFrame(audio=b"\0" * 640, sample_rate=16000, num_channels=1)  # Smart Turn: it is over


def _final(text: str) -> TranscriptionFrame:
    """The last words of an utterance: with Smart Turn's word, the turn ends on them."""
    return TranscriptionFrame(text, "user", "2026-10-30T12:00:00", finalized=True)


COMPLETE = EndOfTurnState.COMPLETE


async def aggregated(
    *frames: Frame,
    timeout_s: float = 5.0,
    unfinished_s: float = 5.0,
    at_a_pause: EndOfTurnState = EndOfTurnState.INCOMPLETE,
) -> Sequence[Frame]:
    """Every frame the user aggregator sends on, with the turn's end answered ahead (`AnticipatedTurnStop`)."""
    stop = AnticipatedTurnStop(turn_analyzer=Analyzer(at_a_pause), unfinished_s=unfinished_s, timeout_s=timeout_s)
    aggregator = UserTurns(
        stop,
        LLMUserAggregatorParams(
            user_turn_strategies=UserTurnStrategies(start=[BackchannelAwareStart()], stop=[stop]),
            empty_user_turn=None,
        ),
    )
    spaced = [g for f in frames for g in (f, SleepFrame(0.05))]  # audio and VAD overtake words sent with them
    down, _ = await run_test(aggregator, frames_to_send=[STTMetadataFrame("stt", ttfs_p99_latency=1.0), *spaced])
    return down


async def turn_frames(
    *frames: Frame,
    timeout_s: float = 5.0,
    unfinished_s: float = 5.0,
    at_a_pause: EndOfTurnState = EndOfTurnState.INCOMPLETE,
) -> list[Frame]:
    """The answers asked for, their withdrawals and the turns written once they ended."""
    return [
        f
        for f in await aggregated(*frames, timeout_s=timeout_s, unfinished_s=unfinished_s, at_a_pause=at_a_pause)
        if isinstance(f, LLMContextFrame | LLMContextUserTurnFrame | UserTurnResponseCancelFrame)
        and not (isinstance(f, LLMContextUserTurnFrame) and f.speculation)
    ]


def said(frames: Sequence[Frame]) -> list[str]:
    """Each answer asked for (`ahead:` at a pause), each withdrawal and each turn written once it ended."""
    seen = []
    for f in frames:
        if isinstance(f, LLMContextFrame):
            last = f.context.get_messages()[-1]
            assert isinstance(last, dict)
            text = last["content"]
            seen.append(f"ahead: {text}" if f.speculation else f"answer: {text}")
        elif isinstance(f, LLMContextUserTurnFrame):
            seen.append(f"ended: {f.text}")
        else:
            seen.append("withdrawn")
    return seen


async def test_the_answer_starts_at_the_pause_and_the_turn_ending_on_the_same_words_asks_no_other() -> None:
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _final("Allume le salon"),
        VADUserStoppedSpeakingFrame(),
        TranscriptionFinalizedFrame(),  # nothing more: the same words
        SILENCE,
    )
    assert said(frames) == ["ahead: Allume le salon", "ended: Allume le salon"]


async def test_speaking_again_or_more_words_at_the_pause_withdraw_the_answer_and_start_another() -> None:
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _words("Allume"),
        VADUserStoppedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),  # not over
        _words("le salon"),
        VADUserStoppedSpeakingFrame(),
        _final("et la cuisine"),  # transcribed late, at the pause
        SILENCE,
    )
    assert said(frames) == [
        "ahead: Allume",
        "withdrawn",
        "ahead: Allume le salon",
        "withdrawn",
        "ahead: Allume le salon et la cuisine",
        "ended: Allume le salon et la cuisine",
    ]


async def test_a_pause_waits_for_its_speech_to_be_transcribed_before_the_answer_starts() -> None:
    """The words of the speech before a pause come after it: nothing starts on the earlier words alone."""
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _words("Allume"),
        VADUserStoppedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),
        VADUserStoppedSpeakingFrame(),
        _final("le salon"),
        SILENCE,
    )
    assert said(frames) == ["ahead: Allume", "withdrawn", "ahead: Allume le salon", "ended: Allume le salon"]


async def test_speech_again_without_new_words_is_answered_ahead_anew_at_the_next_pause() -> None:
    """Pipecat voids the answer when speech resumes: the same words are asked again at the next pause."""
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _words("Allume le salon"),
        VADUserStoppedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),  # a cough
        VADUserStoppedSpeakingFrame(),
        TranscriptionFinalizedFrame(),
        SILENCE,
    )
    assert said(frames) == ["ahead: Allume le salon", "withdrawn", "ahead: Allume le salon", "ended: Allume le salon"]


async def test_a_sentence_complete_at_a_pause_closes_its_turn_even_when_someone_speaks_before_its_words_come() -> None:
    """Its words come a little after the pause: they are its turn's, and the speech that started meanwhile, short enough
    to end before them too, opens another."""
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        VADUserStoppedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),  # someone else
        VADUserStoppedSpeakingFrame(),
        _final("Éteins la cuisine."),
        SILENCE,
        _final("Tu viens ?"),
        SILENCE,
        at_a_pause=COMPLETE,
    )
    assert [s for s in said(frames) if s.startswith("ended")] == ["ended: Éteins la cuisine.", "ended: Tu viens ?"]


async def test_a_sound_without_words_does_not_keep_the_next_speech_out_of_the_turn_for_long() -> None:
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        VADUserStoppedSpeakingFrame(),  # a door
        VADUserStartedSpeakingFrame(),
        *[frame for _ in range(6) for frame in (SleepFrame(0.2), SILENCE)],
        VADUserStoppedSpeakingFrame(),
        _final("Allume le salon."),
        SILENCE,
        at_a_pause=COMPLETE,
    )
    assert [s for s in said(frames) if s.startswith("ended")] == ["ended: Allume le salon."]


async def test_a_turn_ending_on_more_words_than_were_answered_is_answered_on_its_own() -> None:
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _words("Allume"),
        VADUserStoppedSpeakingFrame(),
        SILENCE,  # over for Smart Turn, the last words still on their way
        _final("le salon"),
    )
    assert said(frames) == ["ahead: Allume", "withdrawn", "ended: Allume le salon", "answer: Allume le salon"]


async def test_an_answer_started_at_a_pause_that_the_turn_never_settles_is_withdrawn() -> None:
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(), _words("Allume"), VADUserStoppedSpeakingFrame(), SleepFrame(0.3), timeout_s=0.1
    )
    assert said(frames)[:2] == ["ahead: Allume", "withdrawn"], "withdrawn before the session's end flushes the turn"


async def test_a_television_that_talks_on_after_an_unfinished_sentence_does_not_keep_its_turn_open() -> None:
    """The words so far are the turn's, in time; what goes on being said opens another."""
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _words("Éteins la salle de bain."),
        VADUserStoppedSpeakingFrame(),
        VADUserStartedSpeakingFrame(),  # the television, which never pauses
        *[frame for _ in range(6) for frame in (SleepFrame(0.1), SILENCE)],  # audio, during speech
        InterimTranscriptionFrame("Et maintenant", "", ""),
        VADUserStoppedSpeakingFrame(),
        _final("Et maintenant la météo."),
        SILENCE,
        unfinished_s=0.3,
    )
    ends = [s for s in said(frames) if s.startswith("ended")]
    assert ends == ["ended: Éteins la salle de bain.", "ended: Et maintenant la météo."]


async def test_a_long_dictation_with_hesitations_is_one_turn() -> None:
    """Each hesitation comes in time, though the whole lasts longer than one may."""
    hesitation = (VADUserStoppedSpeakingFrame(), SleepFrame(0.3), VADUserStartedSpeakingFrame(), SILENCE)
    frames = await turn_frames(
        VADUserStartedSpeakingFrame(),
        _words("Dis à Ana de passer"),
        *hesitation,
        _words("à la pharmacie"),
        *hesitation,
        _words("avant"),
        *hesitation,
        _final("midi"),
        VADUserStoppedSpeakingFrame(),
        SILENCE,
        unfinished_s=0.8,
    )
    ends = [s for s in said(frames) if s.startswith("ended")]
    assert ends == ["ended: Dis à Ana de passer à la pharmacie avant midi"]


async def test_the_turn_open_as_the_device_falls_asleep_is_said_to_nobody() -> None:
    """A television talking on as the device sleeps: its turn ends there, and none of its words, even transcribed
    late, reach the first turn of the next wake."""
    down = await aggregated(
        VADUserStartedSpeakingFrame(),
        _words("Et maintenant la météo"),
        WakeFrame(awake=False),
        VADUserStoppedSpeakingFrame(),  # its audio stopped: the voice activity gives up
        _final("de demain sur la France"),  # transcribed late
        WakeFrame(awake=True),
        VADUserStartedSpeakingFrame(),
        _words("Richie,"),
        VADUserStoppedSpeakingFrame(),
        _final("allume la cuisine"),
        SILENCE,
    )
    frames = [f for f in down if isinstance(f, LLMContextFrame | LLMContextUserTurnFrame) and not f.speculation]
    assert not [s for s in said(frames) if "météo" in s or "France" in s]
    assert said(frames)[-1] == "ended: Richie, allume la cuisine"
    turns = [type(f) for f in down if isinstance(f, UserStartedSpeakingFrame | UserStoppedSpeakingFrame)]
    assert turns == [UserStartedSpeakingFrame, UserStoppedSpeakingFrame] * 2, "the request opened a turn of its own"
