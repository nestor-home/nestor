"""The voice of satellites end to end, in real time.

Only STT and TTS are simulated; Silero VAD, Smart Turn, aggregation, interruptions and the
transport buffers are the production ones, and the assistant sits behind the `Assistant` port.
The device's wake state is the real one: a scenario wakes it as the device would say it did.
Time budgets are product requirements.
"""

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, cast

import numpy as np
import pytest
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3

from nestor.adapters.channels.satellites.link import SatelliteLink
from nestor.adapters.channels.satellites.settings import TurnSettings
from nestor.adapters.channels.satellites.voice.audio import SatelliteVoice
from nestor.adapters.channels.satellites.voice.closing import ConversationClosing
from nestor.adapters.channels.satellites.voice.replay import ReplayTransport, Utterance
from nestor.adapters.channels.satellites.voice.session import SessionSettings
from nestor.core import ContractError, PersonId, ProviderError, new_id
from nestor.core.i18n import Locale
from nestor.modules.behavior import Behavior
from nestor.modules.channels import Address, Assistant, InboundMessage, Medium, Reply, Signal, Surface
from nestor.modules.cognition.model import ModelRequest, Role, ToolCall, ToolSpec
from nestor.modules.cognition.tools import Tool, Toolbox, ToolContext
from nestor.modules.conversation import (
    Agent,
    Attachments,
    Handled,
    LocalAnswer,
    LocalCommands,
    ModelChoice,
    Passed,
    Persona,
    Recognised,
)
from nestor.modules.household import Household
from nestor.modules.identity import Heard
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    ACKNOWLEDGE,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    DIRECT,
    TEXT_DISPLAY,
    Meaning,
    SatelliteAudioConnected,
    SatelliteAudioDisconnected,
    SatelliteSlept,
    SatelliteWoke,
    Sleep,
    SleepReason,
    Wake,
    wire,
)
from nestor.testing.cognition.model import ScriptedModel
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

from .audio import needs_recordings, needs_say, recording, say
from .doubles import FakeAssistant, FakeLink, FakeSpeech, ScriptedSTT, TimedReply, ToneTTS

ROOM = Address("satellites", "salon")
# A short first sentence, as the persona asks: the voice starts as soon as it is complete.
LONG_REPLY = (
    "Bonne question. Alors, les ours bruns et les grizzlys sont en fait la même espèce, mais le grizzly vit "
    "à l'intérieur des terres en Amérique du Nord, et sa fourrure a des pointes argentées."
)


class _NotForIt(TimedReply):
    """What people add is not said to it."""

    async def continued(self, message: InboundMessage) -> Reply | None:
        return None


class _Deaf(FakeAssistant):
    """Answers `request` with `answer` and keeps silent on the rest, which is not said to it."""

    reply_type = _NotForIt

    def __init__(self, request: str, answer: str | Signal) -> None:
        super().__init__([], ttft_s=0.5)
        self._request, self._answer = request, answer

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> TimedReply:
        self._answers = [self._answer if message.text == self._request else ""]
        return super().respond(message, provisional=provisional)


class Room:
    """The living room's voice, as the satellites channel uses it."""

    def __init__(self, voice: SatelliteVoice, send_timeout_s: float) -> None:
        self.voice, self.send_timeout_s = voice, send_timeout_s

    async def attach(self, transport: ReplayTransport, link: FakeLink | None = None) -> None:
        await self.voice.converse(transport, cast(SatelliteLink, link or FakeLink()))

    async def detach(self, transport: ReplayTransport) -> None:
        await self.voice.leave(transport)

    def reachable(self, to: Address) -> bool:
        return self.voice.reachable(to)

    async def send(self, to: Address, text: str, *, listen: bool = False) -> None:
        await self.voice.say(to, text, self.send_timeout_s, listen=listen)

    async def close(self) -> None:
        await self.voice.close()


def voice_of(
    stt: ScriptedSTT,
    tts: ToneTTS,
    *,
    quiet_s: float = 0.5,
    listen_s: float = 5.0,
    idle_s: float = 10.0,
    question_s: float = 10.0,
    turns: TurnSettings | None = None,
) -> SatelliteVoice:
    settings = SessionSettings(
        quiet_s=quiet_s, listen_s=listen_s, idle_s=idle_s, question_s=question_s, turns=turns or TurnSettings()
    )
    return SatelliteVoice("satellites", speech=FakeSpeech(stt, tts), settings=settings)


@asynccontextmanager
async def serving(
    assistant: Assistant,
    stt: ScriptedSTT,
    tts: ToneTTS,
    *,
    quiet_s: float = 0.5,
    listen_s: float = 5.0,
    idle_s: float = 10.0,
    question_s: float = 10.0,
    send_timeout_s: float = 30.0,
    turns: TurnSettings | None = None,
) -> AsyncGenerator[Room]:
    voice = voice_of(stt, tts, quiet_s=quiet_s, listen_s=listen_s, idle_s=idle_s, question_s=question_s, turns=turns)
    voice.serve(assistant, {}, ice=DIRECT)
    room = Room(voice, send_timeout_s)
    try:
        yield room
    finally:
        await room.close()


async def converse(
    channel: Room,
    transport: ReplayTransport,
    link: FakeLink | None = None,
    *,
    woken_at: float | None = None,
    by: Wake = Wake.MANUAL,
    timeout_s: float = 60,
) -> FakeLink:
    """Run a session of `link` (a new device by default) until the scenario's audio has been played; the device
    wakes `by` hand at `woken_at`, when given. Its link."""
    link = link or FakeLink(clock=transport.clock)
    waking = asyncio.create_task(wake_at(link, transport, woken_at, by)) if woken_at is not None else None
    session = asyncio.create_task(channel.attach(transport, link))
    try:
        async with asyncio.timeout(timeout_s):
            await transport.clock.input_done.wait()
    finally:
        await channel.detach(transport)
        await session
        if waking is not None:
            await waking
    return link


async def wake_at(link: FakeLink, transport: ReplayTransport, at_s: float, by: Wake = Wake.MANUAL) -> float:
    """Wake the device about `at_s`; when it woke, on the scenario's clock."""
    await transport.clock.sleep_until(at_s)
    heard = by is Wake.WORD
    if by is Wake.LISTEN:  # asked by the core first, then confirmed by the device (W5)
        link.wake.listen()
    await link.wake.wake(by, word="hey jarvis" if heard else None, score=0.9 if heard else None)
    return transport.clock.now()


async def send_at(channel: Room, transport: ReplayTransport, at_s: float, text: str, *, listen: bool = False) -> None:
    await transport.clock.sleep_until(at_s)
    await channel.send(ROOM, text, listen=listen)


@needs_recordings("complet-01")
async def test_the_assistant_answers_shortly_after_the_user_stops_speaking() -> None:
    rec = recording("complet-01")  # « Salut Richie, ça va ? »
    utterance, (start, end) = rec.at(0.5)
    transport = ReplayTransport([utterance], tail_s=4)
    assistant = FakeAssistant(["Ça va très bien, et toi ?"], ttft_s=0.3)
    tts = ToneTTS(transport.clock, ttfb_s=0.1)
    async with serving(assistant, ScriptedSTT(transport, [rec.text], spans=[(start, end)]), tts) as channel:
        await converse(channel, transport, woken_at=0.3)

    first_sound = transport.playback.first_sound_after(end)
    assert first_sound is not None, "the assistant said nothing"
    # Simulated providers take 0.4 s: the rest is the loop's own cost (turn detection included).
    assert first_sound - end < 1.3, f"answered {first_sound - end:.2f} s after the end of speech"
    [message] = assistant.messages
    assert (message.address, message.sender, message.text) == (ROOM, None, rec.text)  # a place, no account
    assert tts.texts == ["Ça va très bien, et toi ?"], "a healthy conversation never falls back"
    assert assistant.replies[0].heard is None, "an answer played to its end is not interrupted"


@needs_say
async def test_speech_cuts_the_assistant_off_quickly_and_it_learns_only_what_was_heard() -> None:
    question = say(0.5, "C'est quoi la différence entre un ours brun et un grizzly ?")
    barge_in_at = question.end_s + 4.0  # in the middle of the long second sentence
    barge_in = say(barge_in_at, "Attends, attends, et les ours polaires ?")
    transport = ReplayTransport([question, barge_in], tail_s=6)
    assistant = FakeAssistant([LONG_REPLY, "Les ours polaires, c'est une autre espèce."])
    stt = ScriptedSTT(transport, ["C'est quoi la différence entre un ours brun et un grizzly ?",
                                  "Attends, attends, et les ours polaires ?"])  # fmt: skip
    async with serving(assistant, stt, ToneTTS(transport.clock)) as channel:
        await converse(channel, transport, woken_at=0.3)

    playback = transport.playback
    assert playback.first_sound_after(question.end_s) is not None
    cut = playback.sound_stops_after(barge_in_at)
    assert cut is not None and cut - barge_in_at < 0.5, f"cut after {cut and cut - barge_in_at:.2f} s"
    assert playback.first_sound_after(barge_in.end_s) is not None, "the question that cut in got no answer"
    # A pause in the question that cut in may end a turn early (« Attends, attends, » is complete):
    # the voice decides how many messages it makes, and the replies to those cut before a word was
    # played learn that nothing was heard.
    first, *unheard, last = assistant.replies
    assert first.heard == "Bonne question.", "only the sentence played before the cut was heard"
    assert all(reply.heard == "" for reply in unheard)
    assert last.heard is None, "the answer to the question that cut in was played to its end"
    assert " ".join(m.text for m in assistant.messages[1:]) == "Attends, attends, et les ours polaires ?"


@needs_recordings("hesitation-01")
async def test_a_hesitation_mid_sentence_does_not_trigger_an_answer() -> None:
    rec = recording("hesitation-01")  # « Je voudrais que tu... euh... que tu baisses le chauffage »
    utterance, (start, end) = rec.at(0.5)
    transport = ReplayTransport([utterance], tail_s=4)
    assistant = FakeAssistant(["C'est fait."], clock=transport.clock)
    async with serving(
        assistant, ScriptedSTT(transport, [rec.text], spans=[(start, end)]), ToneTTS(transport.clock)
    ) as channel:
        await converse(channel, transport, woken_at=0.3)

    assert assistant.arrivals, "the assistant never answered"
    assert assistant.arrivals[0] >= end - 0.05, "answered in the middle of the sentence"
    assert len(assistant.messages) == 1


async def _talk_over_a_monologue(item_id: str) -> tuple[float, float, ReplayTransport, FakeAssistant]:
    """The device listens while the assistant speaks, as after a question it asked."""
    rec = recording(item_id)
    utterance, (start, end) = rec.at(3.0 - rec.speech_start_s)
    transport = ReplayTransport([utterance], tail_s=4)
    assistant = FakeAssistant(["D'accord, je m'arrête."])
    async with serving(
        assistant, ScriptedSTT(transport, [rec.text], spans=[(start, end)]), ToneTTS(transport.clock)
    ) as channel:
        monologue = asyncio.create_task(send_at(channel, transport, 0.1, LONG_REPLY))
        link = FakeLink()
        listening = asyncio.create_task(wake_at(link, transport, 1.0, Wake.LISTEN))
        await converse(channel, transport, link)
        await monologue
        await listening
    return start, end, transport, assistant


@needs_recordings("backchannel-01")
async def test_a_backchannel_neither_cuts_the_assistant_off_nor_reaches_it() -> None:
    start, end, transport, assistant = await _talk_over_a_monologue("backchannel-01")  # « Mmh. »
    stops = transport.playback.sound_stops_after(start, min_gap_s=0.3)
    assert stops is not None and stops > end + 1.5, "« mmh » cut the assistant off"
    assert not assistant.messages, "an acknowledgement was sent to the assistant"


@needs_recordings("interruption-01")
async def test_a_real_interruption_cuts_the_assistant_off_quickly() -> None:
    start, _, transport, assistant = await _talk_over_a_monologue("interruption-01")  # « Attends, stop. »
    cut = transport.playback.sound_stops_after(start, min_gap_s=0.3)
    assert cut is not None and cut - start < 0.6, f"cut after {cut and cut - start:.2f} s"
    assert [m.text for m in assistant.messages] == ["Attends, stop."], "the interruption got no answer"


@needs_say
async def test_an_unprompted_message_waits_until_the_user_has_been_answered() -> None:
    question = say(0.5, "Tu peux me rappeler d'acheter du pain ce soir ?")
    transport = ReplayTransport([question], tail_s=6)
    assistant = FakeAssistant(["C'est noté."])
    tts = ToneTTS(transport.clock)
    stt = ScriptedSTT(transport, ["Tu peux me rappeler d'acheter du pain ce soir ?"])
    async with serving(assistant, stt, tts, idle_s=1.0) as channel:
        announcement = asyncio.create_task(send_at(channel, transport, 1.0, "Ta lessive est terminée."))
        await converse(channel, transport, woken_at=0.3)
        await announcement

    assert tts.texts == ["C'est noté.", "Ta lessive est terminée."]
    (answered_at, _), (announced_at, _) = tts.spoken
    answer_ends = transport.playback.sound_stops_after(answered_at)
    assert answer_ends is not None and announced_at >= answer_ends, "the message talked over the answer"


async def test_an_unprompted_message_is_spoken_promptly_in_a_quiet_room() -> None:
    transport = ReplayTransport([], tail_s=3)
    tts = ToneTTS(transport.clock)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), tts) as channel:
        announcement = asyncio.create_task(send_at(channel, transport, 0.5, "Ta lessive est terminée."))
        await converse(channel, transport)
        await announcement

    first_sound = transport.playback.first_sound_after(0.5)
    assert first_sound is not None and first_sound - 0.5 < 1.0, "the message waited in a quiet room"
    assert tts.texts == ["Ta lessive est terminée."]


async def test_an_unprompted_message_fails_when_nobody_is_connected() -> None:
    transport = ReplayTransport([])
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock)) as channel:
        assert not channel.reachable(ROOM)
        with pytest.raises(ProviderError) as refused:
            await channel.send(ROOM, "Ta lessive est terminée.")
    assert refused.value.transient


async def test_an_unprompted_message_not_spoken_in_time_fails_and_is_never_spoken_later() -> None:
    transport = ReplayTransport([], tail_s=2)
    tts = ToneTTS(transport.clock)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), tts, quiet_s=1.0, send_timeout_s=0.3) as channel:
        session = asyncio.create_task(converse(channel, transport))
        await asyncio.sleep(0.1)
        assert channel.reachable(ROOM)
        with pytest.raises(ProviderError) as refused:
            await channel.send(ROOM, "Ta lessive est terminée.")
        await session
    assert refused.value.transient
    assert not tts.texts, "the sender gave up (and wrote it elsewhere): saying it now would repeat it"


async def test_closing_the_channel_ends_its_sessions_and_their_pending_messages() -> None:
    transport = ReplayTransport([], tail_s=30)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock), quiet_s=60) as channel:
        session = asyncio.create_task(channel.attach(transport))
        await asyncio.sleep(0.2)
        pending = [asyncio.create_task(channel.send(ROOM, text)) for text in ("Ta lessive est terminée.", "Il pleut.")]
        await asyncio.sleep(0.2)
        await channel.close()
        async with asyncio.timeout(10):
            await session
            results = await asyncio.gather(*pending, return_exceptions=True)
        assert all(isinstance(r, ProviderError) and r.transient for r in results)
        assert not channel.reachable(ROOM)
        await channel.detach(transport)  # a client leaving after the session ended changes nothing
        await channel.attach(ReplayTransport([]))  # nor does one arriving once the channel is closed
        assert not channel.reachable(ROOM)


async def test_a_session_cannot_start_before_the_channel_serves_an_assistant() -> None:
    transport = ReplayTransport([])
    voice = voice_of(ScriptedSTT(transport, []), ToneTTS(transport.clock))
    with pytest.raises(ContractError):
        await voice.converse(transport, cast(SatelliteLink, FakeLink()))


async def test_a_satellite_with_a_screen_shows_what_it_says() -> None:
    transport = ReplayTransport([], tail_s=3)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, TEXT_DISPLAY)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock)) as channel:
        session = asyncio.create_task(channel.attach(transport, link))
        await asyncio.sleep(0.2)
        await channel.send(ROOM, "Ta lessive est terminée.")
        await channel.detach(transport)
        await session
    assert [m.text for m in link.sent if isinstance(m, wire.TextIntent)] == ["Ta lessive est terminée."]


async def test_a_satellite_without_a_screen_is_only_spoken_to() -> None:
    transport = ReplayTransport([], tail_s=3)
    link = FakeLink()
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock)) as channel:
        session = asyncio.create_task(channel.attach(transport, link))
        await asyncio.sleep(0.2)
        await channel.send(ROOM, "Ta lessive est terminée.")
        await channel.detach(transport)
        await session
    assert not [m for m in link.sent if isinstance(m, wire.TextIntent)]


def failures_shown(link: FakeLink) -> list[wire.Message]:
    return [m for m in link.sent if isinstance(m, wire.AcknowledgeIntent) and m.meaning == "failed"]


@pytest.mark.parametrize("shows", [True, False], ids=["a device that shows it", "one that cannot"])
async def test_a_transcription_outage_is_shown_on_the_device_never_said(shows: bool) -> None:
    """No word in a voice of the assistant's that it did not write: the device shows the failure, if it can."""
    transport = ReplayTransport([], tail_s=3)
    tts = ToneTTS(transport.clock)
    allowed = (AUDIO_CAPTURE, AUDIO_PLAYBACK, *((ACKNOWLEDGE,) if shows else ()))
    link = FakeLink(*allowed, clock=transport.clock)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, [], fail_at_s=0.5), tts) as channel:
        await converse(channel, transport, link, woken_at=0.2)

    assert tts.texts == [] and not transport.playback.chunks
    assert len(failures_shown(link)) == (1 if shows else 0)


async def test_a_synthesis_outage_is_shown_on_the_device_and_the_voice_goes_on() -> None:
    transport = ReplayTransport([], tail_s=2)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, clock=transport.clock)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock, down=True)) as channel:
        announcement = asyncio.create_task(send_at(channel, transport, 0.5, "Ta lessive est terminée."))
        await converse(channel, transport, link)
        await announcement

    assert not transport.playback.chunks
    assert len(failures_shown(link)) == 1


@needs_say
async def test_whoever_is_in_the_room_is_answered_with_what_their_voice_told() -> None:
    """A satellite is a place: the turn has no account, and its speech went to the voice recognition while it was
    transcribed."""
    question = say(0.5, "Ouvre la porte d'entrée.")
    transport = ReplayTransport([question], tail_s=3)
    lea = Heard(space="s", voiceprint=(1.0,), duration_s=2.0, person=PersonId("lea"), score=0.9, margin=0.8)
    assistant = FakeAssistant(["Je l'ouvre."], voice=lea)
    async with serving(
        assistant, ScriptedSTT(transport, ["Ouvre la porte d'entrée."]), ToneTTS(transport.clock)
    ) as channel:
        await converse(channel, transport, woken_at=0.3)

    [message] = assistant.messages
    assert message.sender is None and message.heard == lea
    assert assistant.heard and len(assistant.heard[-1]) >= 2 * 16000 * 0.5, "about the half-second said, at least"
    assert transport.playback.chunks


def noise(at_s: float, seconds: float) -> Utterance:
    """Loud sound: whatever the room makes, speech or not."""
    pcm = np.random.default_rng(7).integers(-8000, 8000, int(seconds * 16000)).astype(np.int16)
    return Utterance(at_s, pcm, 16000)


async def test_asleep_nothing_of_the_room_goes_further_than_the_device() -> None:
    """C7: until it wakes, the device's audio never reaches the transcription; once woken, it does."""
    for woken_at, heard in ((None, False), (0.2, True)):
        transport = ReplayTransport([noise(0.5, 1.0)], tail_s=1)
        stt = ScriptedSTT(transport, [], spans=[])
        async with serving(FakeAssistant([]), stt, ToneTTS(transport.clock)) as channel:
            await converse(channel, transport, woken_at=woken_at)
        assert (stt.received > 0) is heard, f"woken at {woken_at}: {stt.received} bytes transcribed"


async def test_a_wake_nobody_speaks_after_goes_back_to_sleep_without_a_turn() -> None:
    """C8: a false wake ends in `intent.sleep {no_speech}`, without a call to the model, and reads in the journal."""
    transport = ReplayTransport([], tail_s=1.5)
    assistant = FakeAssistant([])
    async with serving(assistant, ScriptedSTT(transport, []), ToneTTS(transport.clock), listen_s=0.5) as channel:
        link = await converse(channel, transport, woken_at=0.2)

    slept = [m for m in link.sent if isinstance(m, wire.SleepIntent)]
    assert slept == [wire.SleepIntent(reason=SleepReason.NO_SPEECH)]
    assert not assistant.messages
    [woke] = await link.journal.history(SatelliteWoke)
    [asleep] = await link.journal.history(SatelliteSlept)
    assert (woke.by, asleep.reason, asleep.turn) == (Wake.MANUAL, Sleep.NO_SPEECH, False)
    behaviors = [m.behavior for m in link.sent if isinstance(m, wire.BehaviorIntent)]
    assert behaviors[:2] == [Behavior.LISTENING, Behavior.IDLE], "the body shows it listens, then sleeps"
    audio = await link.journal.history(SatelliteAudioConnected, SatelliteAudioDisconnected)
    assert [type(e) for e in audio] == [SatelliteAudioConnected, SatelliteAudioDisconnected]


@pytest.mark.parametrize(
    ("announced", "to_someone_there", "awaits", "listens"),
    [
        ("Mamie, tu as pris ton médicament ?", True, True, True),
        ("Mamie, tu as pris ton médicament ?", False, True, False),
        ("Mamie, tu as pris ton médicament ?", True, False, False),
        ("Ta lessive est terminée.", True, True, False),
    ],
    ids=["question", "maybe nobody there", "not here", "no question"],
)
async def test_a_question_said_unprompted_opens_the_microphone_once_played_where_it_may(
    announced: str, to_someone_there: bool, awaits: bool, listens: bool
) -> None:
    """C9: `intent.listen` follows the question once it has been played whole (W5 counts from there), only when it
    was said to the person known to be there and the household lets the device wait for answers; nobody answering,
    the device sleeps again."""
    transport = ReplayTransport([], tail_s=4)
    link = FakeLink(clock=transport.clock)
    link.awaits_answers = awaits
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock), listen_s=0.5) as room:
        announcement = asyncio.create_task(send_at(room, transport, 0.3, announced, listen=to_someone_there))
        await converse(room, transport, link)
        await announcement

    asked = [t for t, m in link.timed if isinstance(m, wire.ListenIntent)]
    assert bool(asked) is listens
    if listens:
        played = transport.playback.sound_stops_after(0.3, min_gap_s=0.3)
        assert played is not None and played - 0.1 <= asked[0] < played + 1.0, "not right after the question"
        [woke] = await link.journal.history(SatelliteWoke)
        [asleep] = await link.journal.history(SatelliteSlept)
        assert (woke.by, asleep.reason, asleep.turn) == (Wake.LISTEN, Sleep.NO_SPEECH, False)
    else:
        assert not await link.journal.history(SatelliteWoke)


async def test_a_device_that_does_not_take_intent_listen_is_never_said_to_listen() -> None:
    """W5 leaves it to the device: unconfirmed, nothing opens and the journal says nothing woke."""
    transport = ReplayTransport([], tail_s=4)
    link = FakeLink(clock=transport.clock)
    link.confirms = False
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock), listen_s=0.5) as room:
        announcement = asyncio.create_task(send_at(room, transport, 0.3, "Tu as faim ?", listen=True))
        await converse(room, transport, link)
        await announcement

    assert [m for m in link.sent if isinstance(m, wire.ListenIntent)], "it was asked"
    assert not await link.journal.history(SatelliteWoke)
    assert not link.wake.awake
    assert not [m for m in link.sent if isinstance(m, wire.SleepIntent)], "nothing to close"


async def test_the_wake_word_said_over_the_assistant_cuts_it_off() -> None:
    transport = ReplayTransport([], tail_s=4)
    link = FakeLink(clock=transport.clock)
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock)) as room:
        announcement = asyncio.create_task(send_at(room, transport, 0.2, LONG_REPLY))
        waking = asyncio.create_task(wake_at(link, transport, 2.0, Wake.WORD))
        await converse(room, transport, link)
        await announcement
        woke_at = await waking

    cut = transport.playback.sound_stops_after(woke_at)
    assert cut is not None and cut - woke_at < 0.5, f"cut after {cut and cut - woke_at:.2f} s"
    [woke] = await link.journal.history(SatelliteWoke)
    assert (woke.by, woke.word, woke.score) == (Wake.WORD, "hey jarvis", 0.9)


@needs_say
@pytest.mark.parametrize(("answer", "window_s"), [("Il est midi.", 1.5), ("Il est midi. Tu veux un rappel ?", 3.0)])
async def test_an_answer_keeps_the_conversation_open_until_nothing_more_is_said(answer: str, window_s: float) -> None:
    """C8: an answer played to its end leaves the device listening, for `question_s` when it asks the person
    something, `idle_s` otherwise; with nothing said to the assistant meanwhile, it sleeps (`no_speech`), after a
    turn."""
    question = say(0.5, "Quelle heure est-il ?")
    transport = ReplayTransport([question], tail_s=7)
    async with serving(
        FakeAssistant([answer]), ScriptedSTT(transport, ["Quelle heure est-il ?"]), ToneTTS(transport.clock),
        listen_s=1.0, idle_s=1.5, question_s=3.0,
    ) as room:  # fmt: skip
        link = await converse(room, transport, woken_at=0.3)

    [asleep] = await link.journal.history(SatelliteSlept)
    assert (asleep.reason, asleep.turn) == (Sleep.NO_SPEECH, True)
    [(told, _)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    played = transport.playback.sound_stops_after(question.end_s + 0.2, min_gap_s=0.3)
    assert played is not None and window_s - 0.1 <= told - played < window_s + 0.7, (
        f"slept {told - (played or 0):.2f} s after its answer"
    )


@needs_say
async def test_closing_the_conversation_puts_the_device_to_sleep_once_the_goodbye_is_played() -> None:
    """The person says they are done; the model closes the conversation while it answers: the goodbye is heard whole,
    then the device sleeps (`ended`)."""
    thanks = say(0.5, "Merci, ce sera tout.")
    transport = ReplayTransport([thanks], tail_s=4)
    assistant = FakeAssistant(["Avec plaisir, bonne soirée."], ttft_s=0.4)
    async with serving(assistant, ScriptedSTT(transport, ["Merci, ce sera tout."]), ToneTTS(transport.clock),
                       idle_s=30) as room:  # fmt: skip

        async def close() -> None:  # the model calls `end_conversation` while it answers
            closing = ConversationClosing(room.voice)
            assert not closing.tools_for(ToolContext(address=ROOM)), "offered with no conversation open"
            while not assistant.messages:
                await asyncio.sleep(0.02)
            assert not closing.tools_for(ToolContext(address=Address("satellites", "cuisine")))
            [end] = closing.tools_for(ToolContext(address=ROOM))
            await end.run({}, ToolContext(address=ROOM))

        closing = asyncio.create_task(close())
        link = await converse(room, transport, woken_at=0.3)
        await closing

    [(told, sleep)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    played = transport.playback.sound_stops_after(thanks.end_s + 0.2, min_gap_s=0.3)
    assert sleep == wire.SleepIntent(reason=SleepReason.ENDED)
    assert played is not None and played - 0.1 <= told < played + 0.5, "not right after the goodbye"
    [asleep] = await link.journal.history(SatelliteSlept)
    assert (asleep.reason, asleep.turn) == (Sleep.ENDED, True)


@needs_say
async def test_speaking_again_after_the_conversation_was_closed_keeps_it_open() -> None:
    """The model closed the conversation, but the person cuts its goodbye with something more: the answer to that is
    not a goodbye, the device stays awake for it and sleeps only once nothing more is said (`no_speech`)."""
    thanks = say(0.5, "Merci, ce sera tout.")
    more = say(thanks.end_s + 3.0, "Attends, encore une question ?")
    transport = ReplayTransport([thanks, more], tail_s=5)
    assistant = FakeAssistant([LONG_REPLY, "Oui ?"])
    stt = ScriptedSTT(transport, ["Merci, ce sera tout.", "Attends, encore une question ?"])
    async with serving(assistant, stt, ToneTTS(transport.clock), idle_s=1.5, question_s=1.5) as room:

        async def close() -> None:  # the model calls `end_conversation` while it answers the thanks
            while not assistant.messages:
                await asyncio.sleep(0.02)
            await room.voice.end(ROOM)

        closing = asyncio.create_task(close())
        link = await converse(room, transport, woken_at=0.3)
        await closing

    assert [m for m in link.sent if isinstance(m, wire.SleepIntent)] == [wire.SleepIntent(reason=SleepReason.NO_SPEECH)]


@needs_say
async def test_talk_not_said_to_the_assistant_does_not_keep_the_conversation_open() -> None:
    """The first words after the wake are said to the assistant; people talking to each other once it answered: it
    keeps silent, and the conversation still ends `idle_s` after its answer, not after their talk."""
    question = say(0.5, "Quelle heure est-il ?")
    aside = say(question.end_s + 2.2, "Tu as vu ce qu'il a dit ?")
    transport = ReplayTransport([question, aside], tail_s=5)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "Tu as vu ce qu'il a dit ?"])
    assistant = FakeAssistant(["Il est midi.", ""])
    async with serving(assistant, stt, ToneTTS(transport.clock), idle_s=3.0) as room:
        link = await converse(room, transport, woken_at=0.3)

    assert [m.aside for m in assistant.messages] == [False, True], "only what follows the answer may be aside"

    [(told, _)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    played = transport.playback.sound_stops_after(question.end_s + 0.2, min_gap_s=0.3)
    assert played is not None and 2.9 <= told - played < 3.7, f"slept {told - (played or 0):.2f} s after its answer"


@needs_say
async def test_an_answer_nobody_heard_is_no_answer() -> None:
    """Its speech failed: the next turn is still said to the assistant, not heard aside."""
    question = say(0.5, "Quelle heure est-il ?")
    script = [question, say(question.end_s + 2.0, "Allume la lumière.")]
    transport = ReplayTransport(script, tail_s=3)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "Allume la lumière."])
    assistant = FakeAssistant(["Il est midi.", "C'est allumé."])
    async with serving(assistant, stt, ToneTTS(transport.clock, down=True)) as room:
        await converse(room, transport, woken_at=0.3)

    assert [m.aside for m in assistant.messages] == [False, False]


@needs_say
async def test_speaking_while_a_slow_answer_is_on_its_way_does_not_put_the_device_to_sleep() -> None:
    """C8: the window waits while the reply to a turn said to the assistant is on its way; a person adding to a
    question the assistant takes long to answer, as the window would have run out, is listened to until their turn
    ends, and answered."""
    question = say(0.5, "Quelle heure est-il ?")
    more = say(question.end_s + 3.5, "Et la météo de demain après-midi à Paris ?")  # the window would have run out
    transport = ReplayTransport([question, more], tail_s=9)
    said = ["Quelle heure est-il ?", "Et la météo de demain après-midi à Paris ?"]
    stt = ScriptedSTT(transport, said)
    assistant = FakeAssistant(["Il est midi.", "Il fera beau."], ttft_s=6.0)
    async with serving(assistant, stt, ToneTTS(transport.clock), listen_s=3.0, idle_s=4.0) as room:
        link = await converse(room, transport, woken_at=0.3, timeout_s=90)

    assert [(m.text, m.aside) for m in assistant.messages] == [(text, False) for text in said]
    answered = transport.playback.first_sound_after(more.end_s)
    assert answered is not None, "the last words were not answered"
    assert all(t > answered for t, m in link.timed if isinstance(m, wire.SleepIntent)), "asleep before the answer"


@needs_say
async def test_a_quick_action_done_puts_the_device_to_sleep_at_once() -> None:
    """W8: done and shown without a word, the exchange is over: the device sleeps, without full attention."""
    order = say(0.5, "Allume la lumière.")
    transport = ReplayTransport([order], tail_s=2)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, clock=transport.clock)
    stt = ScriptedSTT(transport, ["Allume la lumière."])
    async with serving(FakeAssistant([Signal.DONE]), stt, ToneTTS(transport.clock), idle_s=5.0) as room:
        await converse(room, transport, link, woken_at=0.3)

    [(shown, _)] = [(t, m) for t, m in link.timed if m == wire.AcknowledgeIntent(meaning=Meaning.DONE)]
    [(told, sleep)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    assert sleep == wire.SleepIntent(reason=SleepReason.ENDED)
    assert 0 <= told - shown < 0.3, f"slept {told - shown:.2f} s after the acknowledgement"
    assert not [m for m in link.sent if isinstance(m, wire.AttentionIntent)]


@needs_say
@pytest.mark.parametrize("gap_s", [0.35, 0.6], ids=["before its words came", "once its answer started"])
@pytest.mark.parametrize(
    ("request_said", "answer"),
    [("Éteins la cuisine.", Signal.DONE), ("Quelle heure est-il ?", "Il est midi.")],
    ids=["an action", "a question"],
)
async def test_someone_speaking_right_after_a_request_does_not_take_it_away(
    gap_s: float, request_said: str, answer: str | Signal
) -> None:
    """The request, complete, is a turn of its own, and goes to its end whatever people say meanwhile."""
    asked = say(0.5, request_said)
    talk = say(asked.end_s + gap_s, "Tu as vu le film qui passait hier soir à la télévision ?")
    transport = ReplayTransport([asked, talk], tail_s=4)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, clock=transport.clock)
    stt = ScriptedSTT(transport, [request_said, "Tu as vu le film qui passait hier soir à la télévision ?"])
    assistant = _Deaf(request_said, answer)
    async with serving(assistant, stt, ToneTTS(transport.clock)) as room:
        await converse(room, transport, link, woken_at=0.3)

    said = [(m.text, r.confirmed, r.heard) for m, r in zip(assistant.messages, assistant.replies, strict=True)]
    if isinstance(answer, Signal):
        assert wire.AcknowledgeIntent(meaning=Meaning.DONE) in link.sent, said
    else:
        assert transport.playback.first_sound_after(asked.end_s) is not None, "never answered"


class _Bathroom(LocalCommands):
    """A home that understands one order, said alone."""

    def __init__(self) -> None:
        self.done: list[str] = []

    async def recognise(self, text: str, language: str) -> Recognised | Passed:
        return Recognised(text, language, text, within_s=1.0) if text == UNFINISHED else Passed.NOT_UNDERSTOOD

    async def act(self, recognised: Recognised) -> LocalAnswer | Passed:
        self.done.append(recognised.done)
        return LocalAnswer(Handled.ACTED, "Fait", recognised.done)


UNFINISHED = "Éteins la salle de bain."


@pytest.fixture
def unfinished(monkeypatch: pytest.MonkeyPatch) -> None:
    """Smart Turn judges the first pause unfinished, as it often does `UNFINISHED`, and the next ones for itself."""
    judged: list[None] = []
    predict = LocalSmartTurnAnalyzerV3._predict_endpoint

    def first_unfinished(self: LocalSmartTurnAnalyzerV3, audio: np.ndarray) -> dict[str, Any]:
        found = predict(self, audio)
        judged.append(None)
        return {"prediction": 0, "probability": 0.1} if len(judged) == 1 else found

    monkeypatch.setattr(LocalSmartTurnAnalyzerV3, "_predict_endpoint", first_unfinished)


def with_a_home(home: _Bathroom, done: list[str]) -> Agent:
    """The real agent behind the voice; its model does all that it reads with one tool, `done`."""

    async def act(arguments: Mapping[str, object], context: ToolContext) -> str:
        done.append(str(arguments["asked"]))
        return "done"

    def does(request: ModelRequest) -> str | ToolCall:
        last = request.messages[-1]
        return "" if last.role is Role.TOOL else ToolCall(new_id(), "lights", {"asked": last.content})

    spec = ToolSpec("lights", "The lights.", {"type": "object", "properties": {}})
    lights = Tool(spec=spec, run=act, acknowledged=bool)
    journal = Journal(MemoryEventLog())
    shown = replace(Surface.bare(ROOM, Medium.SPOKEN), shared=True, signals=frozenset({Signal.DONE, Signal.FAILED}))
    return Agent(
        models=ModelChoice.single(ScriptedModel(*[does] * 20)),
        persona=Persona(name="Nestor", character="", languages=(Locale("fr-FR"),)),
        journal=journal,
        household=Household([]),
        toolbox=Toolbox(journal, [lights]),
        surfaces=lambda address, medium, device=None: shown,
        attachments=Attachments(MemoryBlobStore()),
        commands=home,
    )


@needs_say
@pytest.mark.usefixtures("unfinished")
@pytest.mark.parametrize(
    ("gap_s", "more"),
    [
        (0.5, "Et la cuisine."),
        (0.5, "Non, allume-la."),
        (0.9, "Non, allume-la."),
        (0.5, "Mais pas le miroir."),
        (0.9, "Mais pas le miroir."),
        (0.5, "Tu as vu le film qui passait hier soir à la télévision ?"),  # someone else
    ],
)
async def test_what_follows_an_order_left_unfinished_is_read_with_it_and_done_once(gap_s: float, more: str) -> None:
    """With the real agent: the home would do the first words alone, which may be completed or corrected. The whole is
    the turn: the home does not understand it, the model gets it all."""
    asked = say(0.5, UNFINISHED)
    transport = ReplayTransport([asked, say(asked.end_s + gap_s, more)], tail_s=4)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, clock=transport.clock)
    home, done = _Bathroom(), list[str]()
    stt = ScriptedSTT(transport, [UNFINISHED, more])
    async with serving(with_a_home(home, done), stt, ToneTTS(transport.clock)) as room:
        await converse(room, transport, link, woken_at=0.3)

    assert home.done == [], "done without what was added"
    [whole] = done
    assert f"{UNFINISHED} {more}" in whole
    assert [m for m in link.sent if isinstance(m, wire.AcknowledgeIntent)] == [
        wire.AcknowledgeIntent(meaning=Meaning.DONE)
    ]


@needs_say
@pytest.mark.usefixtures("unfinished")
async def test_an_order_left_unfinished_before_a_television_that_never_pauses_is_done_while_it_talks() -> None:
    television = (
        "et les habitants de la région attendent maintenant que les secours puissent enfin atteindre le village "
        "qui reste coupé du monde depuis la tempête de la semaine dernière"
    )
    asked = say(0.5, UNFINISHED)
    talk = say(asked.end_s + 0.5, television)
    transport = ReplayTransport([asked, talk], tail_s=1)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, clock=transport.clock)
    home = _Bathroom()
    stt = ScriptedSTT(transport, [UNFINISHED, television])
    turns = TurnSettings(unfinished_s=2.0)
    async with serving(with_a_home(home, []), stt, ToneTTS(transport.clock), turns=turns) as room:
        await converse(room, transport, link, woken_at=0.3)

    assert home.done == [UNFINISHED]
    [told] = [t for t, m in link.timed if m == wire.AcknowledgeIntent(meaning=Meaning.DONE)]
    assert told < talk.end_s - 1, f"done at {told:.1f} s, the television talked until {talk.end_s:.1f} s"


@needs_say
async def test_speech_that_starts_while_the_answer_is_synthesised_is_not_talked_over() -> None:
    """Nothing of the answer was audible yet: it is said once they are done."""
    asked = say(0.5, "Quelle heure est-il ?")
    talk = say(asked.end_s + 1.0, "Tu as vu ce qu'il a dit ?")
    transport = ReplayTransport([asked, talk], tail_s=5)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "Tu as vu ce qu'il a dit ?"])
    async with serving(
        _Deaf("Quelle heure est-il ?", "Il est midi."), stt, ToneTTS(transport.clock, ttfb_s=0.9)
    ) as room:
        await converse(room, transport, woken_at=0.3)

    answered = transport.playback.first_sound_after(asked.end_s)
    assert answered is not None and answered > talk.end_s, f"answered at {answered}, they spoke until {talk.end_s:.2f}"


@needs_say
async def test_what_was_being_said_as_the_device_fell_asleep_does_not_open_its_next_wake() -> None:
    talk = say(0.5, "Tu as vu le film qui passait hier soir ?")
    request = say(talk.end_s + 0.6, "Allume la lumière.")
    transport = ReplayTransport([talk, request], tail_s=2)
    stt = ScriptedSTT(transport, ["Tu as vu le film qui passait hier soir ?", "Allume la lumière."])
    assistant = FakeAssistant(["C'est allumé."])
    async with serving(assistant, stt, ToneTTS(transport.clock)) as room:
        link = FakeLink(clock=transport.clock)

        async def doze() -> None:
            await transport.clock.sleep_until(talk.end_s + 0.05)
            await link.wake.sleep(Sleep.CANCELLED)
            await wake_at(link, transport, talk.end_s + 0.25)

        dozing = asyncio.create_task(doze())
        await converse(room, transport, link, woken_at=0.3)
        await dozing

    assert [m.text for m in assistant.messages] == ["Allume la lumière."]


@needs_say
@pytest.mark.parametrize(
    ("by", "heard", "first"),
    [
        (Wake.WORD, "Demain. Richie, allume les lumières du salon", "allume les lumières du salon"),
        (Wake.WORD, "Demain. Hey Jarvis, allume les lumières du salon", "allume les lumières du salon"),
        (Wake.MANUAL, "Demain. Richie, allume les lumières du salon", "Demain. Richie, allume les lumières du salon"),
    ],
    ids=["woken by the word", "woken by the word it still listens for", "woken by hand"],
)
async def test_the_word_that_woke_the_device_is_not_said_to_the_assistant(by: Wake, heard: str, first: str) -> None:
    """W3: woken by its word, the device sends it whole, with what was heard just before; the first turn reaches the
    assistant (its quick actions included) from after the word, the household's or the one the device says it woke on.
    A name said in a later turn, or after a wake by hand, is said to the assistant."""
    request = say(0.3, f"{heard}.")
    script = [request, say(request.end_s + 3.0, "Richie, et la cuisine ?")]
    transport = ReplayTransport(script, tail_s=4)
    stt = ScriptedSTT(transport, [heard, "Richie, et la cuisine ?"])
    assistant = FakeAssistant(["C'est allumé.", "Aussi."])
    async with serving(assistant, stt, ToneTTS(transport.clock)) as room:
        await converse(room, transport, woken_at=0.2, by=by)

    assert [m.text for m in assistant.messages] == [first, "Richie, et la cuisine ?"]


@needs_say
async def test_a_person_who_only_called_the_assistant_is_listened_to_for_their_request() -> None:
    """W3: "Richie." then a pause, after words heard just before it, is a call, not a turn: nothing goes to the
    assistant, the body shows it listens again, and the request that follows is said whole, the name in it too."""
    call = say(0.3, "Demain. Richie.")
    script = [call, say(call.end_s + 2.0, "Quelle heure est-il, Richie ?")]
    transport = ReplayTransport(script, tail_s=3)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, clock=transport.clock)
    stt = ScriptedSTT(transport, ["Demain. Richie.", "Quelle heure est-il, Richie ?"])
    assistant = FakeAssistant(["Il est midi."])
    async with serving(assistant, stt, ToneTTS(transport.clock)) as room:
        await converse(room, transport, link, woken_at=0.2, by=Wake.WORD)

    assert [m.text for m in assistant.messages] == ["Quelle heure est-il, Richie ?"]
    before = [m.behavior for t, m in link.timed if isinstance(m, wire.BehaviorIntent) and t < script[1].at_s]
    assert before == [Behavior.LISTENING, Behavior.THINKING, Behavior.LISTENING], "thinking about nothing"
    assert transport.playback.first_sound_after(script[1].end_s) is not None, "the request was not answered"


async def two_turns(answers: list[str | Signal]) -> tuple[FakeLink, ReplayTransport, list[Utterance]]:
    """A wake, a question, then another turn three seconds after it, answered with `answers`."""
    first = say(0.5, "Quelle heure est-il ?")
    script = [first, say(first.end_s + 3.0, "Et la météo ?")]
    transport = ReplayTransport(script, tail_s=5)
    link = FakeLink(AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, clock=transport.clock)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "Et la météo ?"])
    async with serving(FakeAssistant(answers), stt, ToneTTS(transport.clock), idle_s=2.0, question_s=4.0) as room:
        await converse(room, transport, link, woken_at=0.3)
    return link, transport, script


@needs_say
async def test_the_device_turns_to_the_person_once_as_the_first_answer_with_words_begins() -> None:
    """W8: asked for its full attention before the answer is played to its end, and not again at the next one."""
    link, transport, script = await two_turns(
        ["Il est midi passé de quelques minutes. Tu veux un rappel ?", "Il fera beau."]
    )

    [(at, _)] = [(t, m) for t, m in link.timed if isinstance(m, wire.AttentionIntent)]
    answered = transport.playback.sound_stops_after(script[0].end_s + 0.2, min_gap_s=0.3)
    assert answered is not None and script[0].end_s < at < answered - 1.0


@needs_say
async def test_a_person_speaking_as_the_conversation_runs_out_still_gets_their_turn() -> None:
    """C8: speech that started before the window ran out holds it until its turn is answered: a turn is never cut."""
    question = say(0.5, "Quelle heure est-il ?")
    more = say(question.end_s + 2.3, "Et est-ce que tu peux me dire quel temps il fera demain après-midi à Paris ?")
    transport = ReplayTransport([question, more], tail_s=5)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "Et est-ce que tu peux me dire quel temps il fera demain ?"])
    assistant = FakeAssistant(["Il est midi.", "Il fera beau."])
    async with serving(assistant, stt, ToneTTS(transport.clock), idle_s=1.5) as room:
        link = await converse(room, transport, woken_at=0.3)

    assert len(assistant.messages) == 2, "the window closed while the person spoke"
    [(told, _)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    played = transport.playback.sound_stops_after(more.end_s + 0.2, min_gap_s=0.3)
    assert played is not None and told > played, "asleep before its answer was played"


@needs_say
async def test_a_sentence_left_unfinished_for_a_moment_as_the_conversation_runs_out_still_gets_its_turn() -> None:
    """C8: a turn that opened holds the window past the pauses of a sentence not yet finished."""
    question = say(0.5, "Quelle heure est-il ?")
    start = say(question.end_s + 2.3, "Et demain, il faudra que je")
    end = say(start.end_s + 1.2, "prenne un parapluie ?")
    transport = ReplayTransport([question, start, end], tail_s=5)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "Et demain, il faudra que je", "prenne un parapluie ?"])
    assistant = FakeAssistant(["Il est midi.", "Oui, prends-le."])
    async with serving(assistant, stt, ToneTTS(transport.clock), idle_s=1.5) as room:
        await converse(room, transport, woken_at=0.3)

    assert assistant.messages[-1].text.endswith("prenne un parapluie ?"), "asleep in the middle of the sentence"


@needs_say
async def test_cutting_a_long_answer_short_is_still_heard() -> None:
    """C8: an answer heard in part is an answer: speaking over it, long after the window it followed would have run
    out, opens a turn that is answered."""
    question = say(0.5, "Quelle heure est-il ?")
    bears = say(question.end_s + 2.3, "C'est quoi un grizzly ?")
    stop = say(bears.end_s + 7.0, "Merci, et quelle heure est-il à Tokyo ?")
    transport = ReplayTransport([question, bears, stop], tail_s=5)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", "C'est quoi un grizzly ?", "Et à Tokyo ?"])
    assistant = FakeAssistant(["Il est midi.", LONG_REPLY, "Il est vingt heures."])
    async with serving(assistant, stt, ToneTTS(transport.clock), listen_s=2.0, idle_s=1.5) as room:
        await converse(room, transport, woken_at=0.3)

    assert [m.text for m in assistant.messages][-1] == "Et à Tokyo ?", "asleep as soon as the answer was cut"


@needs_say
async def test_talk_the_assistant_keeps_silent_on_does_not_keep_the_device_awake() -> None:
    """C8: once answered, a television or people talking among themselves, on and on, do not hold the conversation
    open: it ends at most `listen_s` after `idle_s`, while they still talk."""
    question = say(0.5, "Quelle heure est-il ?")
    lines = ["Et maintenant la météo de demain.", "Il fera beau sur toute la France.", "Quelques nuages en Bretagne."]
    talk, at = [], question.end_s + 2.5  # once the answer was played
    for i in range(12):
        talk.append(say(at, lines[i % len(lines)]))
        at = talk[-1].end_s + 0.4
    transport = ReplayTransport([question, *talk], tail_s=2)
    stt = ScriptedSTT(transport, ["Quelle heure est-il ?", *(lines[i % len(lines)] for i in range(12))])
    assistant = FakeAssistant(["Il est midi.", *[""] * 100])
    async with serving(assistant, stt, ToneTTS(transport.clock), listen_s=1.5, idle_s=2.0) as room:
        link = await converse(room, transport, woken_at=0.3, timeout_s=90)

    [(told, sleep)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    assert sleep == wire.SleepIntent(reason=SleepReason.NO_SPEECH)
    played = transport.playback.sound_stops_after(question.end_s + 0.2, min_gap_s=0.3)
    assert played is not None and told - played < 2.0 + 1.5 + 0.7, f"slept {told - (played or 0):.2f} s after it"
    assert told < talk[-1].at_s, "awake until the talk ended"


@needs_say
async def test_talk_that_cuts_the_first_answer_once_heard_does_not_keep_the_device_awake() -> None:
    """C8: an answer cut once heard in part is an answer: talk that cut it, and goes on, lets the device sleep."""
    question = say(0.5, "C'est quoi un grizzly ?")
    lines = ["Et maintenant la météo de demain.", "Il fera beau sur toute la France.", "Quelques nuages en Bretagne."]
    talk, at = [], question.end_s + 3.0  # while the answer plays
    for i in range(12):
        talk.append(say(at, lines[i % len(lines)]))
        at = talk[-1].end_s + 0.4
    transport = ReplayTransport([question, *talk], tail_s=2)
    stt = ScriptedSTT(transport, ["C'est quoi un grizzly ?", *(lines[i % len(lines)] for i in range(12))])
    assistant = FakeAssistant([LONG_REPLY, *[""] * 100])
    async with serving(assistant, stt, ToneTTS(transport.clock), listen_s=1.5, idle_s=2.0) as room:
        link = await converse(room, transport, woken_at=0.3, timeout_s=90)

    [(told, _)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    assert told < talk[-1].at_s, "awake until the talk ended"


@pytest.mark.parametrize(
    ("until_s", "slept_s"), [(1.5, (1.5, 1.85)), (None, (1.9, 2.6))], ids=["a person", "a television"]
)
async def test_the_device_hearing_someone_keeps_the_wake_open_for_a_while(
    until_s: float | None, slept_s: tuple[float, float]
) -> None:
    """C8: the window after a wake does not close while the device says someone speaks near it (its audio may reach
    the core later), for at most one more `listen_s`: a television talking on does not keep it awake."""
    transport = ReplayTransport([], tail_s=3)
    link = FakeLink(clock=transport.clock)

    async def talk() -> None:
        await transport.clock.sleep_until(0.4)
        link.wake.talking = True  # as the link sets it from `observation.speech.activity`
        if until_s is not None:
            await transport.clock.sleep_until(until_s)
            link.wake.talking = False

    talking = asyncio.create_task(talk())
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock), listen_s=1.0) as room:
        await converse(room, transport, link, woken_at=0.2)
    await talking

    [(told, sleep)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    assert sleep == wire.SleepIntent(reason=SleepReason.NO_SPEECH)
    assert slept_s[0] <= told < slept_s[1], f"slept at {told:.2f} s"


async def test_a_wake_whose_audio_never_reaches_the_core_goes_back_to_sleep() -> None:
    """C8: the window waits for the device's first audio after its wake, not for ever."""
    transport = ReplayTransport([], tail_s=4, audio_until_s=0.0)  # none of its audio ever arrives
    async with serving(FakeAssistant([]), ScriptedSTT(transport, []), ToneTTS(transport.clock), listen_s=0.5) as room:
        link = await converse(room, transport, woken_at=0.2)

    [(told, sleep)] = [(t, m) for t, m in link.timed if isinstance(m, wire.SleepIntent)]
    assert sleep == wire.SleepIntent(reason=SleepReason.NO_SPEECH)
    assert 2.4 <= told < 3.3, f"slept at {told:.2f} s"  # listen_s and REACH_S after the wake (0.2 s)


@needs_say
async def test_cutting_the_listening_on_the_device_cuts_the_reply_on_its_way() -> None:
    question = say(0.5, "C'est quoi la différence entre un ours brun et un grizzly ?")
    transport = ReplayTransport([question], tail_s=6)
    assistant = FakeAssistant([LONG_REPLY])
    stt = ScriptedSTT(transport, ["C'est quoi la différence entre un ours brun et un grizzly ?"])
    async with serving(assistant, stt, ToneTTS(transport.clock)) as room:
        link = FakeLink(clock=transport.clock)

        async def cancel() -> float:
            await transport.clock.sleep_until(question.end_s + 3.0)
            await link.wake.sleep(Sleep.CANCELLED)
            return transport.clock.now()

        cancelling = asyncio.create_task(cancel())
        await converse(room, transport, link, woken_at=0.3)
        cut_at = await cancelling

    stops = transport.playback.sound_stops_after(cut_at)
    assert stops is not None and stops - cut_at < 0.5, f"cut after {stops and stops - cut_at:.2f} s"
    assert assistant.replies[0].heard is not None, "the reply did not learn it was cut"
    assert not [m for m in link.sent if isinstance(m, wire.SleepIntent)], "the device cut it itself"


async def test_hanging_up_a_replaced_link_ends_its_session_only() -> None:
    """A newer link of the device took over: hanging up the old one leaves the newer one's session alone."""
    transport, newer = ReplayTransport([], tail_s=2), ReplayTransport([], tail_s=2)
    speech = FakeSpeech(lambda: ScriptedSTT(transport, []), lambda: ToneTTS(transport.clock))
    voice = SatelliteVoice("satellites", speech=speech, settings=SessionSettings())
    old_link, new_link = FakeLink(), FakeLink()
    voice.serve(FakeAssistant([]), {new_link.satellite.id: cast(SatelliteLink, new_link)}, ice=DIRECT)
    room = Room(voice, 30.0)
    try:
        old = asyncio.create_task(room.attach(transport, old_link))
        await asyncio.sleep(0.3)
        new = asyncio.create_task(room.attach(newer, new_link))
        await asyncio.sleep(0.3)
        await voice.hang_up(cast(SatelliteLink, old_link))
        await asyncio.sleep(0.3)
        assert room.reachable(ROOM), "the newer link's session ended too"
    finally:
        await room.close()
    await asyncio.gather(old, new)
    audio = [SatelliteAudioConnected, SatelliteAudioDisconnected]
    old_audio = [type(e) for e in await old_link.journal.history(*audio)]
    new_audio = [type(e) for e in await new_link.journal.history(*audio)]
    assert (old_audio, new_audio) == (audio, audio), "each link's audio goes down once, on its own link"
