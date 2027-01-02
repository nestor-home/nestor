"""The assistant bridge between Pipecat frames: what reaches the assistant, what reaches the synthesis."""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from typing import Any

import pytest
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMContextUserTurnFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    UserTurnResponseCancelFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.transcriptions.language import Language

from nestor.adapters.channels.satellites.voice.bridge import AssistantBridge, HeardTurn, PlayedText
from nestor.adapters.channels.satellites.voice.listener import VoiceListener
from nestor.adapters.channels.satellites.voice.waking import WakeGate
from nestor.adapters.channels.satellites.wake import Wakefulness
from nestor.core import PersonId
from nestor.core.i18n import Locale, among
from nestor.modules.channels import Address, Answer, Assistant, InboundMessage, Reply, Sender, Signal
from nestor.modules.identity import Heard
from nestor.modules.satellites import Sleep, SleepReason, Wake, wire
from nestor.testing.channels import ScriptedAssistant, ScriptedReply

from .doubles import FakeLink

ROOM = Address("voice", "salon")
DEVICE = "reachy"
ANSWER = "Bonjour. Comment vas-tu aujourd'hui ?"
HOUSEHOLD = (Locale("fr-FR"), Locale("en-GB"))


def turn(content: Any, *, speculation: bool = False) -> LLMContextFrame:
    return LLMContextFrame(context=LLMContext([{"role": "user", "content": content}]), speculation=speculation)


async def bridge_for(
    assistant: Assistant, *, quiet_s: float = 0.5, awake: bool = True, signal: Callable[[Signal], None] | None = None
) -> AssistantBridge:
    """The bridge of a device woken by hand, unless not `awake`; `signal` shows the reply's signals."""
    return (await woken(assistant, quiet_s=quiet_s, awake=awake, signal=signal))[0]


async def woken(
    assistant: Assistant,
    *,
    quiet_s: float = 0.5,
    awake: bool = True,
    signal: Callable[[Signal], None] | None = None,
    stands_s: float = 1.5,
) -> tuple[AssistantBridge, Wakefulness]:
    wake = FakeLink().wake
    await wake.audio(True)
    if awake:
        await wake.wake(Wake.MANUAL)
    gate = WakeGate(wake, listen_s=60, idle_s=60, question_s=60)
    played = PlayedText(gate.played)
    heard = HeardTurn(lambda code: None, gate)
    bridge = AssistantBridge(
        assistant, address=ROOM, device=DEVICE, played=played, gate=gate, heard=heard, quiet_s=quiet_s,
        stands_s=stands_s, signal=signal,
    )  # fmt: skip
    return bridge, wake


async def test_a_turn_says_the_household_language_most_of_its_words_were_heard_in() -> None:
    assistant = ScriptedAssistant(lambda _: ANSWER)
    wake = FakeLink().wake
    await wake.audio(True)
    await wake.wake(Wake.MANUAL)
    gate = WakeGate(wake, listen_s=60, idle_s=60, question_s=60)
    played = PlayedText(gate.played)
    heard = HeardTurn(lambda code: among(code, HOUSEHOLD), gate)
    bridge = AssistantBridge(assistant, address=ROOM, device=DEVICE, played=played, gate=gate, heard=heard)
    first = [
        TranscriptionFrame("Hey Richie", "user", "2026-12-15T12:00:00", language=Language.EN),
        TranscriptionFrame("allume la lumière du salon", "user", "2026-12-15T12:00:01", language=Language.FR),
        TranscriptionFrame("bitte", "user", "2026-12-15T12:00:02", language=Language.DE),  # not the household's
        UserStoppedSpeakingFrame(),
        turn("Allume la lumière du salon"),
        SleepFrame(0.1),
    ]
    unsent = [  # a turn that reaches nobody still ends: its words are not the next one's
        TranscriptionFrame("euh bon alors voilà", "user", "2026-12-15T12:00:05", language=Language.FR),
        UserStoppedSpeakingFrame(),
        turn("   "),
        SleepFrame(0.1),
    ]
    then = [
        TranscriptionFrame("turn it off", "user", "2026-12-15T12:00:09", language=Language.EN),
        UserStoppedSpeakingFrame(),
        turn("Turn it off"),
    ]
    pipeline = Pipeline([gate, heard, bridge, played])
    await run_test(pipeline, frames_to_send=[*first, *unsent, *then, SleepFrame(0.2)])

    assert [m.language for m in assistant.messages] == ["fr-FR", "en-GB"]


async def run(bridge: AssistantBridge, frames: Sequence[Frame]) -> list[Frame]:
    # the bridge reads what the played text saw pass behind the "speaker", and tells the gate before it
    down, _ = await run_test(Pipeline([bridge._gate, bridge, bridge._played]), frames_to_send=frames)
    return list(down)


def spoken(frames: list[Frame]) -> str:
    return "".join(f.text for f in frames if isinstance(f, LLMTextFrame))


async def test_a_user_turn_reaches_the_assistant_and_its_reply_goes_to_the_synthesis_as_one_response() -> None:
    assistant = ScriptedAssistant(lambda _: ANSWER)
    down = await run(await bridge_for(assistant), [turn("Salut Richie"), SleepFrame(0.2)])

    [message] = assistant.messages
    assert (message.address, message.sender, message.text) == (ROOM, None, "Salut Richie")  # a place, no account
    assert message.device == DEVICE, "the device that heard it is the turn's surface"
    responses = [f for f in down if isinstance(f, LLMFullResponseStartFrame | LLMFullResponseEndFrame)]
    assert [type(f) for f in responses] == [LLMFullResponseStartFrame, LLMFullResponseEndFrame]
    assert spoken(down) == ANSWER
    assert not any(isinstance(f, LLMContextFrame) for f in down), "the turn itself goes no further"


async def test_a_turn_made_of_text_parts_reaches_the_assistant_as_one_text() -> None:
    assistant = ScriptedAssistant(lambda _: "Oui.")
    parts = [
        {"type": "text", "text": "Allume"},
        {"type": "image_url", "image_url": {}},
        {"type": "text", "text": "le salon"},
    ]
    await run(await bridge_for(assistant), [turn(parts), SleepFrame(0.1)])
    assert [m.text for m in assistant.messages] == ["Allume le salon"]


async def test_turns_without_words_are_not_sent() -> None:
    assistant = ScriptedAssistant(lambda _: "Oui.")
    silent = LLMContextFrame(context=LLMContext([{"role": "assistant", "content": "Bonjour."}]))
    await run(await bridge_for(assistant), [silent, turn("   "), turn(None), SleepFrame(0.1)])
    assert not assistant.messages


def ended(text: str) -> LLMContextUserTurnFrame:
    """The aggregator writes the turn that ended, in order with its frames."""
    return LLMContextUserTurnFrame(text=text, timestamp="")


def before(frames: list[Frame], first: type[Frame], then: type[Frame]) -> bool:
    return next(i for i, f in enumerate(frames) if isinstance(f, first)) < next(
        i for i, f in enumerate(frames) if isinstance(f, then)
    )


async def test_a_turn_answered_from_its_pause_goes_out_once_it_ends_with_the_answer_standing() -> None:
    """The reply starts at the pause, provisional: it goes out only behind the turn's end, which confirms it."""
    assistant = ScriptedAssistant(lambda _: ANSWER)
    bridge = await bridge_for(assistant)
    frames = [turn("Allume le salon", speculation=True), SleepFrame(0.2), ended("Allume le salon"), SleepFrame(0.2)]
    down = await run(bridge, frames)

    [reply] = assistant.replies
    assert reply.confirmed and not reply.dropped
    assert spoken(down) == ANSWER
    assert before(down, LLMContextUserTurnFrame, LLMFullResponseStartFrame), "nothing of it before the turn ended"


async def test_a_first_turn_answered_from_its_pause_spends_the_call() -> None:
    """W3: woken by the word, the first turn is said from after it, answered ahead or not; a name said in the next
    turn is said to the assistant."""
    said: list[str] = []
    assistant = ScriptedAssistant(lambda message: said.append(message.text) or ANSWER)
    wake = FakeLink().wake
    await wake.audio(True)
    await wake.wake(Wake.WORD, word="Richie", score=0.9)
    gate = WakeGate(wake, listen_s=60, idle_s=60, question_s=60)
    bridge = AssistantBridge(assistant, address=ROOM, device=DEVICE, played=PlayedText(gate.played), gate=gate,
                             heard=HeardTurn(lambda code: None, gate))  # fmt: skip
    first = "Richie, allume le salon"
    frames = [turn(first, speculation=True), SleepFrame(0.2), ended(first), SleepFrame(0.3), turn("Merci Richie")]
    await run(bridge, [*frames, SleepFrame(0.3)])

    assert said == ["allume le salon", "Merci Richie"]


@pytest.mark.parametrize("withdrawn_by", [UserTurnResponseCancelFrame, InterruptionFrame])
async def test_an_answer_started_at_a_pause_and_withdrawn_is_dropped_and_the_turn_answered_on_its_own(
    withdrawn_by: type[Frame],
) -> None:
    """The turn went on, or ended on other words: the reply is dropped, and the turn's own context frame is
    answered."""
    assistant = ScriptedAssistant(lambda m: f"Réponse à {m.text}.")
    frames = [turn("Allume le", speculation=True), SleepFrame(0.1), withdrawn_by(), SleepFrame(0.1)]
    down = await run(
        await bridge_for(assistant), [*frames, ended("Allume le salon"), turn("Allume le salon"), SleepFrame(0.2)]
    )

    first, second = assistant.replies
    assert first.dropped and second.confirmed
    assert spoken(down) == "Réponse à Allume le salon."
    responses = [type(f) for f in down if isinstance(f, LLMFullResponseStartFrame | LLMFullResponseEndFrame)]
    assert responses == [LLMFullResponseStartFrame, LLMFullResponseEndFrame], (
        "nothing of the dropped one, not even empty"
    )


LEA = Heard(space="s", voiceprint=(1.0,), duration_s=1.0, person=PersonId("lea"), score=0.9, margin=0.8)


class _SlowToTell(VoiceListener):
    """Who spoke takes a while to tell: the turn may be withdrawn meanwhile."""

    async def heard(self, wait_s: float) -> Heard | None:
        await asyncio.sleep(0.2)
        return LEA


async def test_an_answer_withdrawn_while_who_spoke_is_told_is_never_given() -> None:
    assistant = ScriptedAssistant(lambda m: f"Réponse à {m.text}.", voice=LEA)
    wake = FakeLink().wake
    await wake.audio(True)
    await wake.wake(Wake.MANUAL)
    gate = WakeGate(wake, listen_s=60, idle_s=60, question_s=60)
    bridge = AssistantBridge(
        assistant, address=ROOM, device=DEVICE, played=PlayedText(gate.played), gate=gate,
        heard=HeardTurn(lambda code: None, gate), listener=_SlowToTell(assistant, ROOM),
    )  # fmt: skip
    frames = [turn("Allume le", speculation=True), SleepFrame(0.05), UserTurnResponseCancelFrame(), SleepFrame(0.3)]
    await run(bridge, [*frames, ended("Allume le salon"), turn("Allume le salon"), SleepFrame(0.5)])

    assert given(assistant) == ["Allume le salon"]


def given(assistant: ScriptedAssistant) -> list[str]:
    """The messages answered for good; the other replies were dropped."""
    answered = list(zip(assistant.messages, assistant.replies, strict=True))
    assert all(reply.confirmed or reply.dropped for _, reply in answered)
    return [message.text for message, reply in answered if reply.confirmed]


REQUEST, LONGER = "Éteins la salle de bain.", "Éteins la salle de bain et la cuisine."
TALK = "Tu viens manger ?"


def at_a_pause(heard: str) -> list[Frame]:
    """A turn heard to a pause, judged unfinished, then speech again."""
    again = [UserTurnResponseCancelFrame(), SleepFrame(0.05)]
    return [VADUserStoppedSpeakingFrame(), turn(heard, speculation=True), SleepFrame(0.05), *again]


def over(heard: str) -> list[Frame]:
    return [ended(heard), turn(heard), SleepFrame(0.2)]


def at_home(*actions: str) -> ScriptedAssistant:
    """Recognises `actions`, and answers the rest in words."""
    return ScriptedAssistant(lambda m: Signal.DONE if m.text in actions else f"Réponse à {m.text}")


async def test_an_action_recognised_at_a_pause_is_done_in_time_even_while_someone_still_speaks() -> None:
    """Judged unfinished, and people talk on: the request stands without them, once more could have completed it."""
    signals: list[Signal] = []
    assistant = at_home(REQUEST)
    bridge, wake = await woken(assistant, signal=signals.append, stands_s=0.5)
    running = asyncio.create_task(run(bridge, [UserStartedSpeakingFrame(), *at_a_pause(REQUEST), SleepFrame(0.8)]))
    while not assistant.replies:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)
    assert not assistant.replies[0].confirmed, "more may still complete it"
    await running

    assert given(assistant) == [REQUEST] and signals[-1] is Signal.DONE
    assert not wake.awake, "a quick action ends the exchange"


async def test_an_action_done_before_its_turn_ends_is_not_asked_again_when_it_does() -> None:
    assistant = at_home(REQUEST)
    bridge, _ = await woken(assistant, stands_s=0.1)
    paused = [VADUserStoppedSpeakingFrame(), turn(REQUEST, speculation=True), SleepFrame(0.3)]
    await run(bridge, [*paused, *over(REQUEST)])
    assert [m.text for m in assistant.messages] == [REQUEST]


@pytest.mark.parametrize("paused_again", [False, True], ids=["over at once", "after another pause"])
async def test_longer_words_recognised_too_take_the_place_of_the_action(paused_again: bool) -> None:
    assistant = at_home(REQUEST, LONGER)
    frames = [*at_a_pause(REQUEST), *(at_a_pause(LONGER) if paused_again else [])]
    await run(await bridge_for(assistant), [*frames, *over(LONGER)])
    assert given(assistant) == [LONGER]
    assert [m.text for m in assistant.messages] == [REQUEST, LONGER], "each wording is asked once"


async def test_what_is_said_after_an_action_and_is_no_part_of_it_is_a_turn_of_its_own() -> None:
    assistant = _Slowly(lambda m: Signal.DONE if m.text == REQUEST else f"Réponse à {m.text}")
    down = await run(await bridge_for(assistant), [*at_a_pause(REQUEST), *over(f"{REQUEST} {TALK}")])
    assert given(assistant) == [REQUEST, TALK]
    assert spoken(down) == f"Réponse à {TALK}"


class _Takes(ScriptedReply):
    """An action that takes a moment."""

    async def __aiter__(self) -> AsyncIterator[str | Answer | Signal]:
        async for part in super().__aiter__():
            if part is Signal.DONE:
                await asyncio.sleep(0.2)
            yield part


class _Slowly(ScriptedAssistant):
    reply_type = _Takes


async def test_without_voice_recognition_nothing_is_heard_and_the_turn_says_nobody() -> None:
    assistant = ScriptedAssistant(lambda _: ANSWER)
    await run(await bridge_for(assistant), [turn("Ouvre la porte"), SleepFrame(0.1)])
    [message] = assistant.messages
    assert message.heard is None and not assistant.heard


async def test_cutting_in_tells_the_reply_only_what_was_played_and_stops_its_text() -> None:
    assistant = ScriptedAssistant(lambda _: ANSWER + " Il fait beau dehors, tu as vu ?", word_delay_s=0.05)
    down = await run(
        await bridge_for(assistant),
        [
            turn("Salut"),
            SleepFrame(0.15),
            TTSTextFrame("Bonjour.", "sentence"),  # played behind the speaker
            TTSTextFrame("Comment", "word"),
            SleepFrame(0.05),
            UserStartedSpeakingFrame(),
            SleepFrame(0.3),
        ],
    )

    [reply] = assistant.replies
    assert reply.heard == "Bonjour. Comment"
    cut = next(i for i, f in enumerate(down) if isinstance(f, InterruptionFrame))
    assert not any(isinstance(f, LLMTextFrame) for f in down[cut:]), "text kept flowing after the cut"


async def test_a_reply_played_to_its_end_is_not_interrupted() -> None:
    assistant = ScriptedAssistant(lambda _: ANSWER)
    await run(
        await bridge_for(assistant), [turn("Salut"), SleepFrame(0.2), UserStartedSpeakingFrame(), SleepFrame(0.05)]
    )
    assert assistant.replies[0].heard is None


async def test_a_new_turn_drops_the_unfinished_reply_which_was_not_heard() -> None:
    assistant = ScriptedAssistant(lambda m: f"Réponse à {m.text}, avec beaucoup de mots.", word_delay_s=0.05)
    down = await run(await bridge_for(assistant), [turn("un"), SleepFrame(0.08), turn("deux"), SleepFrame(0.6)])

    first, second = assistant.replies
    assert first.heard == ""
    assert second.heard is None
    assert spoken(down).endswith("Réponse à deux, avec beaucoup de mots.")


class _Going(Reply):
    """Answers slowly; the next words of the person go on with it."""

    def __init__(self, text: str, *, went_on: list[str]) -> None:
        self.text, self._went_on = text, went_on
        self.heard: str | None = None

    async def __aiter__(self) -> AsyncIterator[str]:
        await asyncio.sleep(0.2)
        yield f"Réponse à {self.text}."

    async def interrupt(self, heard: str) -> None:
        self.heard = heard

    async def continued(self, message: InboundMessage) -> Reply | None:
        self._went_on.append(message.text)
        return type(self)(f"{self.text} {message.text}", went_on=self._went_on)


class _Talking(_Going):
    """Starts speaking at once, and goes on slowly."""

    async def __aiter__(self) -> AsyncIterator[str]:
        yield "Réponse"
        await asyncio.sleep(1)
        yield f" à {self.text}."


class _Patient(Assistant):
    def __init__(self, reply: type[_Going] = _Going) -> None:
        self.went_on: list[str] = []
        self.replies: list[_Going] = []
        self._reply = reply

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return None

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        self.replies.append(self._reply(message.text, went_on=self.went_on))
        return self.replies[-1]


async def test_words_said_before_the_reply_is_heard_go_on_with_its_turn() -> None:
    """A sentence said in two goes is one turn: the reply nothing of which was heard is not interrupted, the next
    words continue it, and only the reply to both is spoken."""
    assistant = _Patient()
    down = await run(
        await bridge_for(assistant),
        [turn("Allume la lumière du"), SleepFrame(0.05), UserStartedSpeakingFrame(), turn("salon"), SleepFrame(0.5)],
    )

    [first] = assistant.replies
    assert assistant.went_on == ["salon"]
    assert first.heard is None, "interrupted as if it had been cut"
    assert spoken(down) == "Réponse à Allume la lumière du salon."


async def test_words_after_a_reply_nothing_of_which_was_heard_go_on_with_it_even_from_a_pause() -> None:
    """The next words go on with that reply: nothing starts at the pause, the turn's end continues it."""
    assistant = _Patient()
    frames = [turn("Allume la lumière du"), SleepFrame(0.05), UserStartedSpeakingFrame()]
    down = await run(
        await bridge_for(assistant),
        [*frames, turn("salon", speculation=True), SleepFrame(0.3), ended("salon"), SleepFrame(0.5)],
    )

    assert len(assistant.replies) == 1 and assistant.went_on == ["salon"]
    assert spoken(down) == "Réponse à Allume la lumière du salon."


async def test_once_part_of_the_reply_was_heard_the_next_words_open_their_own_turn() -> None:
    assistant = _Patient(_Talking)
    await run(
        await bridge_for(assistant),
        [
            turn("Quelle heure est-il"),
            SleepFrame(0.1),
            TTSTextFrame("Réponse", "word"),  # played behind the speaker
            SleepFrame(0.05),
            UserStartedSpeakingFrame(),
            turn("et demain"),
            SleepFrame(0.5),
        ],
    )

    first, second = assistant.replies
    assert (first.heard, second.text, assistant.went_on) == ("Réponse", "et demain", [])


class _Stuck(Reply):
    async def __aiter__(self) -> AsyncIterator[str]:
        yield "Je réfléchis"
        await asyncio.sleep(10)

    async def interrupt(self, heard: str) -> None:
        raise RuntimeError("the agent crashed")


class _Failing(Reply):
    async def __aiter__(self) -> AsyncIterator[str]:
        yield "Je "
        raise RuntimeError("the agent crashed")

    async def interrupt(self, heard: str) -> None: ...


class _FailingAssistant(Assistant):
    def __init__(self, reply: type[Reply]) -> None:
        self._reply = reply

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return PersonId("mathis")

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        return self._reply()


async def test_a_failing_assistant_still_closes_its_response_shows_the_failure_and_the_session_goes_on() -> None:
    signals: list[Signal] = []
    bridge = await bridge_for(_FailingAssistant(_Failing), signal=signals.append)
    down = await run(
        bridge, [turn("Salut"), SleepFrame(0.1), InterruptionFrame(), UserStartedSpeakingFrame(), SleepFrame(0.05)]
    )
    assert signals == [Signal.FAILED]
    kinds = [type(f) for f in down if isinstance(f, LLMFullResponseStartFrame | LLMTextFrame | LLMFullResponseEndFrame)]
    assert kinds == [LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame]
    assert any(isinstance(f, UserStartedSpeakingFrame) for f in down)


class _Silent(Reply):
    """Keeps silent: what was heard was not said to it."""

    async def __aiter__(self) -> AsyncIterator[str]:
        return
        yield

    async def interrupt(self, heard: str) -> None: ...


async def test_a_reply_saying_nothing_is_still_one_response_so_the_device_hears_it_ended() -> None:
    down = await run(await bridge_for(_FailingAssistant(_Silent)), [turn("et toi alors"), SleepFrame(0.1)])
    kinds = [type(f) for f in down if isinstance(f, LLMFullResponseStartFrame | LLMTextFrame | LLMFullResponseEndFrame)]
    assert kinds == [LLMFullResponseStartFrame, LLMFullResponseEndFrame]


async def test_an_assistant_failing_to_take_an_interruption_does_not_break_the_session() -> None:
    down = await run(
        await bridge_for(_FailingAssistant(_Stuck)),
        [turn("Salut"), SleepFrame(0.1), InterruptionFrame(), UserStartedSpeakingFrame(), SleepFrame(0.05)],
    )
    assert any(isinstance(f, UserStartedSpeakingFrame) for f in down)


async def test_a_turn_ending_once_the_device_sleeps_is_not_answered() -> None:
    """The person cut the listening (C7): what they had started saying goes nowhere."""
    assistant = ScriptedAssistant(lambda _: "Oui.")
    await run(await bridge_for(assistant, awake=False), [turn("Allume le salon"), SleepFrame(0.1)])
    assert not assistant.messages


async def test_an_announcement_waits_until_the_device_sleeps_and_nobody_speaks_near_it() -> None:
    """C9: awake, someone talks with the assistant; asleep, the device reports whether someone speaks near it."""
    bridge, wake = await woken(ScriptedAssistant(lambda _: ""), quiet_s=0.1)

    async def scene() -> None:
        announcing = asyncio.create_task(bridge.announce("Ta lessive est terminée."))
        await asyncio.sleep(0.3)
        assert not announcing.done(), "spoken while the device listened"
        await wake.sleep(Sleep.CANCELLED)
        wake.talking = True  # as the link sets it from `observation.speech.activity`
        await asyncio.sleep(0.3)
        assert not announcing.done(), "spoken over someone speaking near the device"
        wake.talking = False
        await announcing

    told = asyncio.create_task(scene())
    down = await run(bridge, [SleepFrame(1.2)])
    await told
    assert spoken(down) == "Ta lessive est terminée."


async def test_an_announcement_ending_as_the_device_wakes_leaves_it_listening() -> None:
    """Only the reply to a turn ends the listening: an announcement already on its way when the person woke the device
    does not put it back to sleep."""
    wake = FakeLink().wake
    await wake.audio(True)
    gate = WakeGate(wake, listen_s=60, idle_s=60, question_s=60)
    announced = LLMFullResponseStartFrame()  # the bridge started it while the device slept
    await wake.wake(Wake.WORD, word="hey jarvis", score=0.9)
    await gate.played(announced.id, "Ta lessive est terminée.")
    assert wake.awake


async def test_speech_over_a_request_being_answered_leaves_it_alone() -> None:
    """Whoever speaks before anything of the answer is heard takes nothing from it: with no words to add, or only
    noise, the answer is said once the floor is free."""
    assistant = ScriptedAssistant(lambda _: ANSWER, word_delay_s=0.2)
    talk = [UserStartedSpeakingFrame(), SleepFrame(0.8), UserStoppedSpeakingFrame(), SleepFrame(2)]
    down = await run(await bridge_for(assistant), [turn("Allume le salon"), SleepFrame(0.05), *talk])

    [reply] = assistant.replies
    assert reply.heard is None and spoken(down) == ANSWER
    assert before(down, UserStoppedSpeakingFrame, LLMTextFrame), "said over the person speaking"


async def test_speech_starting_as_a_turn_answered_ahead_ends_does_not_lose_it() -> None:
    """Someone speaks right after the sentence: its end, still on its way to the assistant, confirms its answer."""
    assistant = ScriptedAssistant(lambda _: ANSWER)
    request = "Allume le salon"
    frames = [turn(request, speculation=True), SleepFrame(0.1), UserStartedSpeakingFrame(), ended(request)]
    down = await run(await bridge_for(assistant), [*frames, UserStoppedSpeakingFrame(), SleepFrame(0.5)])

    [reply] = assistant.replies
    assert reply.confirmed and spoken(down) == ANSWER


async def test_an_answer_waits_for_the_floor_only_so_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nestor.adapters.channels.satellites.voice.bridge.FLOOR_S", 0.3)
    assistant = ScriptedAssistant(lambda _: ANSWER)
    television = [UserStartedSpeakingFrame(), SleepFrame(0.8)]
    down = await run(await bridge_for(assistant), [turn("Quelle heure est-il ?"), *television])
    assert spoken(down) == ANSWER, "a television that never stops kept the answer from being said"


class _NotForIt(_Going):
    """What is added was not said to it."""

    async def continued(self, message: InboundMessage) -> Reply | None:
        self._went_on.append(message.text)
        return None


async def test_words_not_said_to_the_assistant_leave_its_answer_alone() -> None:
    assistant = _Patient(_NotForIt)
    aside = [UserStartedSpeakingFrame(), UserStoppedSpeakingFrame(), turn("Tu viens manger ?")]
    down = await run(await bridge_for(assistant), [turn("Quelle heure est-il"), *aside, SleepFrame(0.5)])

    [first] = assistant.replies
    assert assistant.went_on == ["Tu viens manger ?"] and first.heard is None
    assert spoken(down) == "Réponse à Quelle heure est-il."


class _Done(Reply):
    """A quick action done, nothing said of it."""

    async def __aiter__(self) -> AsyncIterator[str | Signal]:
        yield Signal.DONE

    async def interrupt(self, heard: str) -> None: ...


class _Doing(Assistant):
    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return None

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        return _Done()


async def test_an_action_done_is_shown_at_once_while_people_speak_and_ends_the_exchange() -> None:
    """Its sign waits for nobody; the device then sleeps, even in the middle of what people say."""
    signals: list[Signal] = []
    wake = FakeLink().wake
    await wake.audio(True)
    await wake.wake(Wake.MANUAL)
    gate = WakeGate(wake, listen_s=60, idle_s=60, question_s=60)
    played = PlayedText(gate.played)
    heard = HeardTurn(lambda code: None, gate)
    bridge = AssistantBridge(
        _Doing(), address=ROOM, device=DEVICE, played=played, gate=gate, heard=heard, signal=signals.append
    )
    frames = [turn("Allume le salon"), UserStartedSpeakingFrame(), SleepFrame(0.3)]
    down, _ = await run_test(Pipeline([gate, bridge, played]), frames_to_send=frames)
    assert signals == [Signal.DONE] and spoken(list(down)) == ""
    assert not wake.awake


class _Turns(FrameProcessor):
    """Sends the user's turn frames back upstream too, as the user aggregator does: the gate follows them there."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if direction is FrameDirection.DOWNSTREAM and isinstance(
            frame, UserStartedSpeakingFrame | UserStoppedSpeakingFrame
        ):
            await self.push_frame(type(frame)(), FrameDirection.UPSTREAM)
        await self.push_frame(frame, direction)


AUDIO = InputAudioRawFrame(audio=b"\0" * 640, sample_rate=16000, num_channels=1)  # the window starts


async def by_the_word(
    assistant: Assistant, turns: Sequence[Frame], *, listen_s: float = 0.5, talking: bool = False
) -> tuple[FakeLink, str]:
    """A device woken by its word, whose window starts, then hears `turns`: its link, and what it said. `talking`: it
    says someone speaks near it all along."""
    link = FakeLink()
    await link.wake.audio(True)
    await link.wake.wake(Wake.WORD, word="Richie", score=0.4)
    link.wake.talking = talking
    gate = WakeGate(link.wake, listen_s=listen_s, idle_s=60, question_s=60)
    played = PlayedText(gate.played)
    heard = HeardTurn(lambda code: None, gate)
    bridge = AssistantBridge(assistant, address=ROOM, device=DEVICE, played=played, gate=gate, heard=heard)
    down, _ = await run_test(Pipeline([gate, heard, _Turns(), bridge, played]), frames_to_send=[AUDIO, *turns])
    return link, spoken(list(down))


def said(text: str, *, for_s: float = 0.15) -> list[Frame]:
    """A turn heard for `for_s`, which ends on `text`."""
    return [UserStartedSpeakingFrame(), SleepFrame(for_s), UserStoppedSpeakingFrame(), turn(text), SleepFrame(0.05)]


def so_far(texts: Iterable[str], *, each_s: float = 0.1) -> list[Frame]:
    """The transcription so far of a turn said without a pause: `texts`, one every `each_s`."""
    return [frame for text in texts for frame in (InterimTranscriptionFrame(text, "", ""), SleepFrame(each_s))]


def overheard(message: InboundMessage) -> str:
    """The assistant keeps silent on what may not be said to it, unless it was."""
    return "" if message.aside and "cuisine" not in message.text else "C'est fait."


async def test_a_false_wake_before_a_television_says_nothing_and_soon_sleeps() -> None:
    """The device woke on a sound like its word: what follows, without the word at its opening, is heard aside. The
    assistant keeps silent on it, nothing holds the window, and the device sleeps once `listen_s` ran out, however
    long the television talks."""
    assistant = ScriptedAssistant(overheard)
    television = [frame for i in range(20) for frame in said(f"Et voici le programme numéro {i}")]
    link, spoke = await by_the_word(assistant, [*television, SleepFrame(0.1)])

    assert assistant.messages and all(m.aside for m in assistant.messages)
    assert spoke == ""
    assert wire.SleepIntent(reason=SleepReason.NO_SPEECH) in link.sent
    assert len(assistant.messages) <= 5, f"awake for {len(assistant.messages)} turns of the television"


async def test_a_turn_that_opens_with_the_word_is_said_to_the_assistant_and_holds_the_window() -> None:
    """Heard to its first pause with the word at its opening, the turn is said to the assistant: the window waits for
    it and for its answer, however long."""
    assistant = ScriptedAssistant(lambda m: "C'est allumé.", word_delay_s=0.4)
    call = [
        UserStartedSpeakingFrame(),
        SleepFrame(0.1),
        turn("Richie, allume le", speculation=True),
        SleepFrame(0.6),  # past the window
        UserStoppedSpeakingFrame(),
        turn("Richie, allume le salon"),
        SleepFrame(1.2),
    ]
    link, spoke = await by_the_word(assistant, call, listen_s=0.3)

    # answered ahead from its pause, then whole once it ended
    assert [(m.text, m.aside) for m in assistant.messages] == [("allume le", False), ("allume le salon", False)]
    assert spoke == "C'est allumé."
    assert link.wake.awake


async def test_a_call_said_in_two_goes_is_said_to_the_assistant_whole() -> None:
    """The second part goes on with the reply to the first, nothing of which was heard: said to the assistant too."""
    assistant = ScriptedAssistant(lambda m: "C'est allumé.", word_delay_s=0.5)
    call = [*said("Richie, allume la lumière du"), *said("salon"), SleepFrame(1.5)]
    link, _ = await by_the_word(assistant, call, listen_s=1.0)

    assert [(m.text, m.aside) for m in assistant.messages] == [("allume la lumière du", False), ("salon", False)]
    assert link.wake.awake


async def test_the_word_said_alone_is_a_call_and_what_follows_is_said_to_the_assistant() -> None:
    assistant = ScriptedAssistant(lambda m: "Il est midi.")
    _, spoke = await by_the_word(assistant, [*said("Richie."), *said("Quelle heure est-il ?"), SleepFrame(0.3)])

    assert [(m.text, m.aside) for m in assistant.messages] == [("Quelle heure est-il ?", False)]
    assert spoke == "Il est midi."


async def test_a_request_whose_word_was_misheard_is_heard_aside_and_still_answered() -> None:
    """The transcription wrote the word otherwise: the request reaches the assistant as heard, aside, and its
    answer is said."""
    assistant = ScriptedAssistant(overheard)
    _, spoke = await by_the_word(assistant, [*said("Riti, éteins la cuisine"), SleepFrame(0.3)])

    assert [(m.text, m.aside) for m in assistant.messages] == [("Riti, éteins la cuisine", True)]
    assert spoke == "C'est fait."


async def test_the_word_heard_after_talk_heard_aside_calls_the_assistant() -> None:
    assistant = ScriptedAssistant(overheard)
    turns = [*said("On se retrouve après la pub"), *said("Richie, éteins la télé"), SleepFrame(0.3)]
    _, spoke = await by_the_word(assistant, turns, listen_s=2.0)

    assert [(m.text, m.aside) for m in assistant.messages] == [
        ("On se retrouve après la pub", True),
        ("éteins la télé", False),
    ]
    assert spoke == "C'est fait."


async def test_a_call_said_without_a_pause_holds_the_window_from_its_first_words() -> None:
    """The word heard at the opening of the turn so far calls the assistant: the window waits for the turn, said
    without a pause for much longer than the window and its hold."""
    assistant = ScriptedAssistant(lambda m: "Je lui dis.")
    request = "Richie, dis à Camille que je rentre plus tard ce soir parce que le train est en retard"
    words = request.split()
    heard = so_far(" ".join(words[:n]) for n in range(1, len(words) + 1))
    call = [UserStartedSpeakingFrame(), *heard, UserStoppedSpeakingFrame(), turn(request), SleepFrame(0.35)]
    link, spoke = await by_the_word(assistant, call, talking=True)

    assert [(m.text, m.aside) for m in assistant.messages] == [(request.removeprefix("Richie, "), False)]
    assert spoke == "Je lui dis."
    assert link.wake.awake


async def test_a_call_heard_then_heard_otherwise_no_longer_holds_the_window() -> None:
    """The transcription so far took a sound for the word, then wrote it otherwise: the window runs again, and the
    device sleeps within its bound while the talk goes on."""
    assistant = ScriptedAssistant(overheard)
    talk = so_far(["Richie", *(f"Ricci et voici le programme {i}" for i in range(25))])
    link, spoke = await by_the_word(assistant, [UserStartedSpeakingFrame(), *talk], talking=True)

    assert spoke == ""
    assert wire.SleepIntent(reason=SleepReason.NO_SPEECH) in link.sent


class _Synthesis(FrameProcessor):
    """Gives what it is told `after_s` later, and forgets it when it is interrupted."""

    def __init__(self, after_s: float) -> None:
        super().__init__()
        self._after_s = after_s
        self._giving: list[asyncio.Task[None]] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            for giving in self._giving:
                giving.cancel()
        if isinstance(frame, LLMFullResponseStartFrame | LLMTextFrame | LLMFullResponseEndFrame):
            self._giving.append(asyncio.create_task(self._give(frame)))
        else:
            await self.push_frame(frame, direction)

    async def _give(self, frame: Frame) -> None:
        await asyncio.sleep(self._after_s)
        await self.push_frame(frame)


class _Hesitates(_Going):
    """Takes a while to tell whether the next words were said to it: they were not."""

    async def __aiter__(self) -> AsyncIterator[str]:
        yield f"Réponse à {self.text}."

    async def continued(self, message: InboundMessage) -> Reply | None:
        await asyncio.sleep(0.4)
        self._went_on.append(message.text)
        return type(self)(f"{self.text} {message.text}", went_on=self._went_on)


@pytest.mark.parametrize("talks", [True, False], ids=["someone speaks", "its turn is put to it"])
async def test_an_answer_in_the_synthesis_is_not_heard_over_someone_nor_while_it_is_asked_about_more(
    talks: bool,
) -> None:
    """Not audible yet, it is taken back: said once the floor is free, or never when the next words change it."""
    bridge = await bridge_for(_Patient(_Hesitates))
    over = [SleepFrame(0.5), UserStoppedSpeakingFrame()] if talks else [turn("demain")]
    started = [UserStartedSpeakingFrame()] if talks else []
    frames = [turn("Quelle heure"), SleepFrame(0.1), *started, *over, SleepFrame(1)]
    down, _ = await run_test(Pipeline([bridge._gate, bridge, _Synthesis(0.3), bridge._played]), frames_to_send=frames)
    assert spoken(list(down)) == ("Réponse à Quelle heure." if talks else "Réponse à Quelle heure demain.")
    if talks:
        assert before(list(down), UserStoppedSpeakingFrame, LLMTextFrame), "said over the person speaking"


class _Breaks(Assistant):
    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return None

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        raise RuntimeError("the agent crashed")


async def test_a_turn_the_assistant_breaks_on_does_not_keep_the_device_awake() -> None:
    link, _ = await by_the_word(_Breaks(), [*said("Richie, allume le salon"), SleepFrame(2)])
    assert not link.wake.awake


async def test_an_answer_to_talk_heard_aside_that_comes_once_the_device_sleeps_is_not_said() -> None:
    assistant = ScriptedAssistant(lambda m: "Oui, je crois.", word_delay_s=1)
    link, spoke = await by_the_word(assistant, [*said("Tu viens manger ?"), SleepFrame(4)])
    assert assistant.messages and not link.wake.awake
    assert spoke == ""
