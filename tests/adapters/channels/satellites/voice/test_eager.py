import asyncio
from collections.abc import AsyncIterator

from pipecat.frames.frames import LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from nestor.adapters.channels.satellites.voice.bridge import AssistantBridge, HeardTurn, PlayedText
from nestor.adapters.channels.satellites.voice.replay import ScenarioClock
from nestor.adapters.channels.satellites.voice.waking import WakeGate
from nestor.adapters.models.pipecat.eager import ResponseWatcher, SentenceFlushFrame
from nestor.core import PersonId
from nestor.modules.channels import Address, Answer, Assistant, InboundMessage, Reply, Sender
from nestor.modules.satellites import Wake

from .doubles import FakeLink, ToneTTS


class _ThinkingAloud(Reply):
    """Says a short sentence, then goes quiet while it calls a tool."""

    async def __aiter__(self) -> AsyncIterator[str | Answer]:
        yield "Je regarde ça."
        yield Answer("Je regarde ça.", last=False)
        await asyncio.sleep(1.0)
        yield "Il fait beau."
        yield Answer("Il fait beau.")

    async def interrupt(self, heard: str) -> None: ...


class _Assistant(Assistant):
    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return PersonId("mathis")

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        return _ThinkingAloud()


async def test_the_first_sentence_is_not_held_back_while_the_assistant_calls_a_tool() -> None:
    clock = ScenarioClock()
    tts = ToneTTS(clock, ttfb_s=0.0, secs_per_char=0.001)
    link = FakeLink()
    await link.wake.audio(True)
    await link.wake.wake(Wake.MANUAL)
    gate = WakeGate(link.wake, listen_s=60, idle_s=60, question_s=60)
    played = PlayedText(gate.played)
    bridge = AssistantBridge(
        _Assistant(),
        address=Address("voice", "salon"),
        device="reachy",
        played=played,
        gate=gate,
        heard=HeardTurn(lambda code: None, gate),
    )
    turn = LLMContextFrame(context=LLMContext([{"role": "user", "content": "Quel temps fait-il ?"}]))
    clock.start()
    await run_test(Pipeline([gate, bridge, ResponseWatcher(), tts, played]), frames_to_send=[turn, SleepFrame(1.5)])

    (first_at, first), (second_at, second) = tts.spoken
    assert (first, second) == ("Je regarde ça.", "Il fait beau.")
    # the tool call takes 1 s: held back for it, the first would come with the second (from the turn, not the start
    # of the pipeline, whose setup a loaded machine slows down)
    assert second_at - first_at > 0.5, f"the first sentence came {second_at - first_at:.2f} s before the second"


async def test_a_flush_with_nothing_pending_says_nothing_more() -> None:
    clock = ScenarioClock()
    tts = ToneTTS(clock, ttfb_s=0.0, secs_per_char=0.001)
    clock.start()
    frames = [LLMFullResponseStartFrame(), LLMTextFrame("Bonjour."), SentenceFlushFrame(), SleepFrame(0.1)]
    await run_test(tts, frames_to_send=[*frames, SentenceFlushFrame(), LLMFullResponseEndFrame(), SleepFrame(0.1)])
    assert tts.texts == ["Bonjour."]
