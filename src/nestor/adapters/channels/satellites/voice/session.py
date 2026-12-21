"""One satellite's voice: its own realtime pipeline from the microphone to the speaker.

transport in → wake gate (asleep: nothing further) → (voice listener) → STT → heard language → user turns (VAD,
Smart Turn, backchannels, the voice followed, answers started at a pause) → assistant bridge
→ response watcher → TTS (eager flush) → transport out → played text
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from pipecat.observers.user_bot_latency_observer import LatencyBreakdown, MeasuredFrom, UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from nestor.adapters.channels.satellites.settings import IDLE_S, LISTEN_S, OTHER_VOICE_BELOW, QUESTION_S, TurnSettings
from nestor.adapters.channels.satellites.voice.bridge import AssistantBridge, HeardLanguage, PlayedText
from nestor.adapters.channels.satellites.voice.embodiment import Embodiment
from nestor.adapters.channels.satellites.voice.listener import VoiceListener
from nestor.adapters.channels.satellites.voice.resilience import SpeechFailures
from nestor.adapters.channels.satellites.voice.speech import Speech
from nestor.adapters.channels.satellites.voice.turns import user_turns
from nestor.adapters.channels.satellites.voice.waking import WakeGate
from nestor.adapters.channels.satellites.wake import Wakefulness
from nestor.adapters.models.pipecat import SAMPLE_RATE
from nestor.adapters.models.pipecat.eager import ResponseWatcher
from nestor.modules.behavior import Body
from nestor.modules.channels import Address, Assistant, Signal

logger = logging.getLogger(__name__)

OUT_SAMPLE_RATE = 24000


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionSettings:
    turns: TurnSettings = field(default_factory=TurnSettings)
    quiet_s: float = 0.5  # silence required before an unprompted message is spoken
    listen_s: float = LISTEN_S  # how long the microphone stays open for speech after a wake or a question
    idle_s: float = IDLE_S  # how long a conversation stays open after an answer with nothing said to the assistant
    question_s: float = QUESTION_S  # the same after an answer that asks the person something
    other_voice_below: float | None = OTHER_VOICE_BELOW  # another voice than the one followed; `None`: follow none


class VoiceSession:
    """`run` lasts as long as the client; `stop` ends it from elsewhere (disconnection, closing)."""

    def __init__(
        self,
        transport: BaseTransport,
        *,
        speech: Speech,
        assistant: Assistant,
        address: Address,
        device: str,
        settings: SessionSettings,
        wake: Wakefulness,
        body: Body | None = None,
        shown: Callable[[str], None] | None = None,
        signal: Callable[[Signal], None] | None = None,
    ) -> None:
        """`device` is the device heard, whose turns these are; `wake` its wake state; `body` is animated in sync with
        the played audio; `shown` receives what is said, to show it; `signal` shows a signal of the turn without a word
        (the reply's, and a speech provider that failed)."""
        self.address, self.wake = address, wake
        self._gate = gate = WakeGate(
            wake, listen_s=settings.listen_s, idle_s=settings.idle_s, question_s=settings.question_s
        )
        played = PlayedText(gate.played)
        listener = (
            VoiceListener(assistant, address, other_below=settings.other_voice_below)
            if assistant.voice_wait_s
            else None
        )
        language = HeardLanguage(speech.recognised)
        self._bridge = AssistantBridge(
            assistant,
            address=address,
            device=device,
            played=played,
            gate=gate,
            language=language,
            listener=listener,
            quiet_s=settings.quiet_s,
            shown=shown,
            signal=signal,
        )
        pipeline = Pipeline(
            [
                transport.input(),
                gate,
                *([listener] if listener else []),
                speech.stt(),
                language,
                user_turns(settings.turns),
                self._bridge,
                ResponseWatcher(),
                speech.tts(),
                transport.output(),
                played,
            ]
        )
        latency = UserBotLatencyObserver()
        latency.add_event_handler("on_latency_breakdown", self._log_latency)
        embodiment = [Embodiment(body, transport.output())] if body is not None else []
        self._worker = PipelineWorker(
            pipeline,
            params=PipelineParams(
                audio_in_sample_rate=SAMPLE_RATE, audio_out_sample_rate=OUT_SAMPLE_RATE, enable_metrics=True
            ),
            observers=[latency, SpeechFailures(signal), *embodiment],
            idle_timeout_secs=None,
            enable_rtvi=False,
        )
        self._runner = WorkerRunner(handle_sigint=False)

    async def run(self) -> None:
        await self._runner.add_workers(self._worker)
        await self._runner.run()

    async def stop(self) -> None:
        await self._runner.cancel()

    async def say(self, text: str, *, listen: bool = False) -> None:
        """Speak an unprompted message once nobody is speaking; `listen`: the room may be heard for the answer."""
        await self._bridge.announce(text, listen=listen)

    async def end(self) -> None:
        """The conversation is closed: the device sleeps once the reply on its way is played."""
        if self.wake.awake:
            await self._gate.end()

    async def _log_latency(self, _observer: UserBotLatencyObserver, breakdown: LatencyBreakdown) -> None:
        if breakdown.measured_from is not MeasuredFrom.USER_SILENCE:
            return  # an announcement, timed from when the device connected: no one waited for it
        lines = "\n".join(breakdown.turn_contribution_lines())
        logger.info("voice: turn latency in %s\n%s", self.address, lines)
