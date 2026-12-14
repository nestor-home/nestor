"""The assistant never goes silent without a sign when a speech provider fails.

Model failures are the agent's business (it signals them in its reply); the channel covers its own providers: when
the transcription or the synthesis fails, the device shows that the assistant could not answer (`Signal.FAILED`),
once per turn, with no word in a voice that may be the one that failed. A device that shows no signal (it was not
allowed `device.acknowledge`) shows nothing: the failure is logged all the same.
"""

import logging
from collections.abc import Callable

from pipecat.frames.frames import BotStartedSpeakingFrame, ErrorFrame, UserStartedSpeakingFrame
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService

from nestor.modules.channels import Signal

logger = logging.getLogger(__name__)


class SpeechFailures(BaseObserver):
    """Watches the speech providers' errors, logs them and signals at most once per user turn (`signal`, where the
    device shows it), never over an answer already heard."""

    def __init__(self, signal: Callable[[Signal], None] | None) -> None:
        super().__init__()
        self._signal = signal
        self._signalled_this_turn = False

    async def on_push_frame(self, data: FramePushed) -> None:
        if not data.first_push:
            return
        frame = data.frame
        if isinstance(frame, ErrorFrame) and isinstance(frame.processor, STTService | TTSService):
            self._failed("transcription" if isinstance(frame.processor, STTService) else "synthesis")
        elif isinstance(frame, UserStartedSpeakingFrame):
            self._signalled_this_turn = False
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._signalled_this_turn = True

    def _failed(self, provider: str) -> None:
        if self._signalled_this_turn:
            return
        self._signalled_this_turn = True
        logger.warning("voice: the %s failed%s", provider, ", the device shows it" if self._signal else "")
        if self._signal is not None:
            self._signal(Signal.FAILED)
