import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import FramePushed
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from nestor.adapters.channels.satellites.voice.embodiment import Embodiment, WakeFrame, asks
from nestor.modules.behavior import Behavior, Expression
from nestor.testing.behavior import RecordingBody


class Scene:
    def __init__(self) -> None:
        self.output, self.elsewhere = FrameProcessor(), FrameProcessor()
        self.body = RecordingBody()
        self.embodiment = Embodiment(self.body, self.output)

    async def push(self, frame: Frame, *, source: FrameProcessor | None = None) -> None:
        source = source or self.elsewhere
        await self.embodiment.on_push_frame(FramePushed(source, source, frame, FrameDirection.DOWNSTREAM, 0))

    async def played(self, text: str) -> None:
        await self.push(TTSTextFrame(text, "word"), source=self.output)

    @property
    def behaviors(self) -> list[Behavior]:
        return [b for _, b in self.body.behaviors]


async def test_asleep_the_body_does_not_follow_a_turn_said_to_nobody() -> None:
    """The turn open as the device fell asleep ends after it: the body stays idle."""
    scene = Scene()
    for frame in (WakeFrame(awake=True), UserStartedSpeakingFrame(), WakeFrame(awake=False),
                  UserStoppedSpeakingFrame(), UserStartedSpeakingFrame()):  # fmt: skip
        await scene.push(frame)
    assert scene.behaviors == [Behavior.LISTENING, Behavior.IDLE]


async def test_the_body_follows_the_wake_cycle() -> None:
    """Listening once woken, idle once asleep; awake after an answer, the wake cycle says what comes next."""
    scene = Scene()
    for frame in (WakeFrame(awake=True), UserStartedSpeakingFrame(), UserStoppedSpeakingFrame(),
                  BotStartedSpeakingFrame(), WakeFrame(awake=True), BotStoppedSpeakingFrame()):  # fmt: skip
        await scene.push(frame)
    assert scene.behaviors == [Behavior.LISTENING, Behavior.THINKING, Behavior.SPEAKING, Behavior.LISTENING]
    await scene.push(InterruptionFrame())  # the person cut the listening while it answered
    await scene.push(WakeFrame(awake=False))
    await scene.push(BotStartedSpeakingFrame())  # then an announcement, asleep
    await scene.push(BotStoppedSpeakingFrame())
    assert scene.behaviors[-3:] == [Behavior.IDLE, Behavior.SPEAKING, Behavior.IDLE]


async def test_cut_off_by_the_user_the_body_keeps_listening() -> None:
    scene = Scene()
    await scene.push(WakeFrame(awake=True))
    await scene.push(BotStartedSpeakingFrame())
    await scene.push(UserStartedSpeakingFrame())
    await scene.push(BotStoppedSpeakingFrame())
    assert scene.behaviors == [Behavior.LISTENING, Behavior.SPEAKING, Behavior.LISTENING]


async def test_a_tag_animates_the_body_when_it_is_played_and_words_make_beats() -> None:
    scene = Scene()
    await scene.push(TTSTextFrame("[laughs] Pas encore joué.", "sentence"))  # not out of the speaker yet
    assert not scene.body.expressions

    await scene.played("[laughs] Ah ça,")
    await scene.played("[clears")  # a tag split across two words
    await scene.played("throat] bon.")
    assert [e for _, e in scene.body.expressions] == [Expression.JOY, Expression.AHEM]
    assert len(scene.body.beats) == 3, "tags are not words"


async def test_unknown_tags_are_not_expressions() -> None:
    scene = Scene()
    await scene.played("[dances] Voilà.")
    assert not scene.body.expressions


@pytest.mark.parametrize(
    ("said", "question"),
    [
        ("Tu as pris ton médicament ?", True),
        ("Tu veux que je l'allume ?»", True),
        ("Il a dit « on y va ? » ", True),
        ("Ça te va ? [laughs]", True),
        ("你吃药了吗\uff1f", True),
        ("هل أخذت دواءك؟", True),
        ("C'est fait.", False),
        ("Pourquoi ? Parce qu'il pleut.", False),
        ("", False),
    ],
)
def test_a_question_is_what_ends_with_a_question_mark_whatever_closes_it(said: str, question: bool) -> None:
    assert asks(said) is question
