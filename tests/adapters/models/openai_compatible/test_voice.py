"""OpenAI-compatible voice: the transcription and speech contracts over mocked `/audio/*` endpoints, as OpenAI,
Groq or a local Kokoro-FastAPI server answer, and the services the satellites' voice runs."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx

from nestor.adapters.models.openai_compatible import speech, transcription
from nestor.adapters.models.openai_compatible.speech import OpenAICompatibleSpeech
from nestor.adapters.models.openai_compatible.transcription import OpenAICompatibleTranscription
from nestor.adapters.models.pipecat.eager import EagerSentenceFlush
from nestor.core.i18n import Locale
from nestor.modules.channels import SpeechModel, TranscriptionModel
from nestor.runtime.plugins import Services
from nestor.testing.channels import OGG, SpeechModelContract, TranscriptionModelContract
from nestor.testing.i18n import EchoLocalizer

BASE_URL = "https://voice.test/v1"
KEY = "sk-voice-0123456789"
FILE_PART = rb'name="file"; filename="([^"]*)"\r\nContent-Type: [^\r]+\r\n\r\n(.*?)\r\n--'


def heard(request: httpx.Request) -> httpx.Response:
    """What the recording holds, when the request names a file whose extension says its format."""
    if request.headers.get("Authorization") != f"Bearer {KEY}":
        return httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {KEY[:6]}…"}})
    [(name, recording)] = re.findall(FILE_PART, request.content, re.S)
    assert name.endswith(b".ogg"), "some servers read the format from the extension"
    return httpx.Response(200, json={"text": f" {recording.decode()} "})


PCM = b"\x01\x00" * 4800  # 0.2 s of 24 kHz mono 16-bit audio


def spoken(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    if body["response_format"] == "pcm":
        return httpx.Response(200, content=PCM)
    if body["response_format"] != "opus":
        return httpx.Response(200, content=b"ID3 an mp3")  # the API's default
    return httpx.Response(200, content=OGG + body["input"].encode())


@pytest.fixture(autouse=True)
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{BASE_URL}/audio/transcriptions").mock(side_effect=heard)
        router.post(f"{BASE_URL}/audio/speech").mock(side_effect=spoken)
        router.post("https://down.test/v1/audio/speech").respond(503, json={"error": {"message": "overloaded"}})
        yield router


class TestTranscription(TranscriptionModelContract):
    def model(self) -> OpenAICompatibleTranscription:
        return OpenAICompatibleTranscription(
            base_url=BASE_URL, api_key=KEY, model="whisper-1", languages=(Locale("fr-FR"),)
        )

    def recording(self) -> tuple[bytes, str, str]:
        return b"rappelle-moi le pain", "audio/ogg; codecs=opus", "pain"

    def unavailable_model(self) -> OpenAICompatibleTranscription:
        return OpenAICompatibleTranscription(
            base_url=BASE_URL, api_key="sk-revoked", model="whisper-1", languages=(Locale("fr-FR"),)
        )


class TestSpeech(SpeechModelContract):
    def model(self) -> OpenAICompatibleSpeech:
        return OpenAICompatibleSpeech(base_url=BASE_URL, api_key=None, model="kokoro", voice="ff_siwis")

    def unavailable_model(self) -> OpenAICompatibleSpeech:
        return OpenAICompatibleSpeech(base_url="https://down.test/v1", api_key=None, model="kokoro", voice="ff_siwis")


def test_each_session_gets_its_own_services_and_speech_does_not_wait_for_more_text(tmp_path: Path) -> None:
    services = Services(tmp_path, localizer=EchoLocalizer(), languages=(Locale("fr-FR"),))
    endpoint = {"base_url": "http://localhost:8880/v1"}  # a local server asks for no key
    ears = transcription.create(endpoint | {"model": "whisper-1"}, "ears", services)
    mouth = speech.create(endpoint | {"model": "kokoro", "voice": "ff_siwis"}, "mouth", services)
    assert isinstance(ears, TranscriptionModel) and isinstance(mouth, SpeechModel)
    assert ears.stt() is not ears.stt()
    assert isinstance(mouth.tts(), EagerSentenceFlush), "a complete sentence is spoken without waiting for more"


@pytest.mark.parametrize(
    ("languages", "sent"), [(("fr-FR",), b'name="language"\r\n\r\nfr\r\n'), (("fr-FR", "en-GB"), None)]
)
async def test_a_recording_is_heard_in_the_household_s_language_unless_it_speaks_several(
    tmp_path: Path, api: respx.MockRouter, languages: tuple[str, ...], sent: bytes | None
) -> None:
    services = Services(tmp_path, localizer=EchoLocalizer(), languages=tuple(Locale(code) for code in languages))
    settings = {"base_url": BASE_URL, "api_key": KEY, "model": "whisper-1"}
    async with transcription.create(settings, "ears", services) as ears:
        assert isinstance(ears, TranscriptionModel)
        assert await ears.transcribe(b"bonjour", "audio/ogg") == "bonjour"
    body = api.calls.last.request.content
    assert (sent in body) if sent else (b'name="language"' not in body), "a language sent is a language forced"


@pytest.mark.parametrize(("base_url", "audio"), [(BASE_URL, PCM), ("https://down.test/v1", b"")])
async def test_the_satellites_voice_speaks_in_the_server_s_own_voice_or_says_it_cannot(
    api: respx.MockRouter, base_url: str, audio: bytes
) -> None:
    from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame, TTSSpeakFrame
    from pipecat.tests.utils import run_test

    mouth = OpenAICompatibleSpeech(base_url=base_url, api_key=None, model="kokoro", voice="ff_siwis")
    down, up = await run_test(mouth.tts(), frames_to_send=[TTSSpeakFrame("Bonjour.")])

    played = [frame for frame in down if isinstance(frame, TTSAudioRawFrame)]
    assert b"".join(frame.audio for frame in played) == audio
    assert all(frame.sample_rate == 24000 and frame.num_channels == 1 for frame in played)
    assert json.loads(api.calls.last.request.content)["voice"] == "ff_siwis", "a voice OpenAI does not have"
    told = [frame.error for frame in up if isinstance(frame, ErrorFrame)]
    assert any("overloaded" in error for error in told) == (not audio), "an outage is told with the server's reason"
