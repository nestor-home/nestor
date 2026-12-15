import logging

import pytest
from pipecat.frames.frames import BotStartedSpeakingFrame, ErrorFrame, Frame, UserStartedSpeakingFrame
from pipecat.observers.base_observer import FramePushed
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from nestor.adapters.channels.satellites.voice.replay import ReplayTransport, ScenarioClock
from nestor.adapters.channels.satellites.voice.resilience import SpeechFailures
from nestor.modules.channels import Signal

from .doubles import ScriptedSTT, ToneTTS


async def _push(failures: SpeechFailures, frame: Frame) -> None:
    source = FrameProcessor()
    await failures.on_push_frame(FramePushed(source, source, frame, FrameDirection.UPSTREAM, 0))


def _error_from(processor: FrameProcessor) -> ErrorFrame:
    error = ErrorFrame("unavailable")
    error.processor = processor
    return error


async def test_a_speech_provider_that_fails_is_shown_failed_once_per_user_turn() -> None:
    shown: list[Signal] = []
    failures = SpeechFailures(shown.append)
    stt, tts = ScriptedSTT(ReplayTransport([]), []), ToneTTS(ScenarioClock())
    for frame in (_error_from(stt), _error_from(tts), UserStartedSpeakingFrame(), _error_from(tts)):
        await _push(failures, frame)
    assert shown == [Signal.FAILED] * 2


async def test_a_failure_once_the_answer_is_heard_shows_nothing_more() -> None:
    shown: list[Signal] = []
    failures = SpeechFailures(shown.append)
    for frame in (UserStartedSpeakingFrame(), BotStartedSpeakingFrame(), _error_from(ToneTTS(ScenarioClock()))):
        await _push(failures, frame)
    assert shown == []


async def test_errors_from_other_parts_of_the_pipeline_are_not_speech_failures() -> None:
    shown: list[Signal] = []
    await _push(SpeechFailures(shown.append), _error_from(FrameProcessor()))
    assert shown == []


async def test_a_device_that_shows_no_signal_still_has_the_failure_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, "nestor.adapters.channels.satellites.voice.resilience"):
        await _push(SpeechFailures(None), _error_from(ScriptedSTT(ReplayTransport([]), [])))
    assert [r.getMessage() for r in caplog.records] == ["voice: the transcription failed"]
