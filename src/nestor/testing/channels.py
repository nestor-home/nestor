"""Doubles for the channels module (an in-memory channel, a scripted assistant, transcription and speech models, read
marks), and the contracts of the transcription and speech models and of the read marks."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

from nestor.core import PersonId, ProviderError, Unit, Usage, report
from nestor.modules.channels import (
    Address,
    Answer,
    Assistant,
    Attachment,
    AttachmentKind,
    Channel,
    InboundMessage,
    Medium,
    ReadMarks,
    Reply,
    Sender,
    Signal,
    SpeechModel,
    Surface,
    TranscriptionModel,
)
from nestor.modules.identity import Heard
from nestor.testing.usage import consumed, said

OGG = b"OggS"  # how an OGG recording starts


class ScriptedReply(Reply):
    """Signals the message heard where its surface shows it (`heard`), then gives `text` word by word, as a spoken
    reply does, then whole as one message, with `attachments`; stops as soon as it is interrupted. `ending`: what it
    signals then, as the agent does (`Signal.DONE`: an action recognised, done without a word; `Signal.FAILED`: no
    answer could be written).
    `provisional`: nothing comes out of it until it is confirmed."""

    def __init__(
        self,
        text: str,
        *,
        word_delay_s: float = 0.0,
        attachments: tuple[Attachment, ...] = (),
        ending: Signal | None = None,
        provisional: bool = False,
        heard: bool = True,
        then: Callable[[InboundMessage], Reply] | None = None,
    ) -> None:
        """`then`: answers what is added before any of it was heard, in its place."""
        self._then = then
        self._shows_heard = heard
        self._words = text.split()
        self._word_delay_s = word_delay_s
        self._attachments = attachments
        self._ending = ending
        self._released = asyncio.Event()  # confirmed, or dropped
        if not provisional:
            self._released.set()
        self.confirmed = not provisional
        self.heard: str | None = None
        self.closed = False  # nobody would read it any more

    async def __aiter__(self) -> AsyncIterator[str | Answer | Signal]:
        await self._released.wait()
        if self.dropped:
            return
        if self._shows_heard:
            yield Signal.HEARD
        for i, word in enumerate(self._words):
            if self.heard is not None:
                return
            await asyncio.sleep(self._word_delay_s)
            yield word if i == 0 else f" {word}"
        if self._words:  # a turn without words gives no message, as the agent's
            yield Answer(" ".join(self._words), self._attachments)
        if self._ending is not None:
            yield self._ending

    async def recognised(self) -> bool:
        return self._ending is Signal.DONE

    async def interrupt(self, heard: str) -> None:
        if not self.confirmed:
            await self.drop()
        self.heard = heard

    async def continued(self, message: InboundMessage) -> Reply | None:
        assert self._then is not None
        await self.interrupt("")
        return self._then(message)

    async def close(self) -> None:
        self.closed = True
        self.heard = ""

    async def _on_confirm(self) -> None:
        self._released.set()

    async def _on_drop(self) -> None:
        self._released.set()


class ScriptedAssistant(Assistant):
    """Answers with `answer(message)` and keeps every message and reply for inspection; an answer that is a signal
    is a turn without words that ends with it (`Signal.DONE`, `Signal.FAILED`).

    Every account is a household member unless `strangers` lists them; `voice`, when given, is what every speech
    handed to `hear` tells.
    """

    reply_type: type[ScriptedReply] = ScriptedReply

    def __init__(
        self,
        answer: Callable[[InboundMessage], str | Signal],
        *,
        word_delay_s: float = 0.0,
        strangers: frozenset[str] = frozenset(),
        voice: Heard | None = None,
        speaks: bool = False,
        files: tuple[Attachment, ...] = (),
        heard: bool = True,
    ) -> None:
        """`speaks`: it answers a voice message with one, its text recorded as `OGG` followed by it. `files` (a
        picture, a document) go with every answer. `heard`: the surface shows a message heard (a messaging app's
        "typing…"; a satellite does not)."""
        self._answer = answer
        self._shows_heard = heard
        self._files = files
        self._voice = voice
        self._speaks = speaks
        self.heard: list[bytes] = []
        self._strangers = strangers
        self._word_delay_s = word_delay_s
        self.messages: list[InboundMessage] = []
        self.replies: list[ScriptedReply] = []

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return None if sender.id in self._strangers else PersonId(sender.id)

    @property
    def voice_wait_s(self) -> float | None:
        return 0.5 if self._voice else None

    async def hear(self, address: Address, audio: bytes) -> Heard | None:
        self.heard.append(audio)
        return self._voice

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> ScriptedReply:
        self.messages.append(message)
        answered = self._answer(message)
        ending = answered if isinstance(answered, Signal) else None
        text = "" if ending is not None else str(answered)
        voiced = self._speaks and any(a.kind is AttachmentKind.VOICE for a in message.attachments)
        voice = Attachment(kind=AttachmentKind.VOICE, data=OGG + text.encode(), media_type="audio/ogg")
        attachments = ((voice,) if voiced else ()) + self._files
        reply = self.reply_type(
            text,
            word_delay_s=self._word_delay_s,
            attachments=attachments,
            ending=ending,
            provisional=provisional,
            heard=self._shows_heard,
            then=self.respond,
        )
        self.replies.append(reply)
        return reply


class InMemoryChannel(Channel):
    """A text channel driven by the test: `ask` plays a user message and returns the messages of the
    answer, or `None` when the assistant does not know the sender. A spoken one is heard in `room`."""

    name = "in-memory"
    room: str | None = None

    def __init__(self, channel_id: str = "memory") -> None:
        super().__init__(channel_id)
        self._inbox: asyncio.Queue[tuple[InboundMessage, asyncio.Future[tuple[str, ...] | None]] | None] = (
            asyncio.Queue()
        )
        self.sent: list[tuple[Address, str]] = []
        self.files: list[tuple[Attachment, ...]] = []  # what went with each of `sent`
        self.listened: list[bool] = []  # whether the room could be heard for the answer to each of `sent`

    async def serve(self, assistant: Assistant) -> None:
        while (item := await self._inbox.get()) is not None:
            message, answered = item
            if message.sender is not None and assistant.identify(message.address, message.sender) is None:
                answered.set_result(None)
                continue
            try:
                answered.set_result(await assistant.respond(message).collect())
            except Exception as error:
                answered.set_exception(error)

    async def ask(self, text: str, *, sender: str = "user", conversation: str = "main") -> tuple[str, ...] | None:
        message = InboundMessage(address=Address(self.channel_id, conversation), sender=Sender(sender), text=text)
        answered: asyncio.Future[tuple[str, ...] | None] = asyncio.get_running_loop().create_future()
        await self._inbox.put((message, answered))
        return await answered

    @property
    def rooms(self) -> frozenset[str]:
        return frozenset({self.room}) if self.room else frozenset()

    def surface(self, address: Address, medium: Medium, device: str | None = None) -> Surface:
        """A spoken one is a device of its room, anyone there may use."""
        found = super().surface(address, medium, device)
        return replace(found, room=self.room, shared=True) if self.room else found

    async def send(
        self, to: Address, text: str, medium: Medium, attachments: tuple[Attachment, ...], *, listen: bool = False
    ) -> None:
        self.check_serves(to, medium)
        self.sent.append((to, text))
        self.files.append(attachments)
        self.listened.append(listen)

    async def close(self) -> None:
        self._inbox.put_nowait(None)


class InMemoryReadMarks(ReadMarks):
    name = "read-marks"

    def __init__(self) -> None:
        self.positions: dict[str, int] = {}

    async def mark(self, account_id: str, position: int) -> int:
        self.positions[account_id] = max(position, self.positions.get(account_id, 0))
        return self.positions[account_id]

    async def seen(self, account_id: str) -> int:
        return self.positions.get(account_id, 0)


class ReadMarksContract:
    """Behaviour every `ReadMarks` must show. Implement `marks()`; it is used as a context manager."""

    def marks(self) -> ReadMarks:
        raise NotImplementedError

    async def test_each_account_keeps_the_furthest_position_it_read(self) -> None:
        async with self.marks() as marks:
            assert await marks.seen("a") == 0, "never marked: nothing read"
            assert await marks.mark("a", 12) == 12
            assert await marks.mark("a", 5) == 12, "a page showing older messages never moves it back"
            await marks.mark("b", 3)
            assert (await marks.seen("a"), await marks.seen("b")) == (12, 3)


class ScriptedTranscription(TranscriptionModel):
    """Hears in each recording its bytes, as text; `failing` raises `ProviderError` instead."""

    name = "scripted"

    def __init__(self, *, failing: bool = False) -> None:
        super().__init__()
        self.failing = failing

    async def transcribe(self, audio: bytes, media_type: str) -> str:
        if self.failing:
            raise ProviderError(self.name, "transcription unavailable", transient=True)
        report(Usage({Unit.AUDIO_SECONDS: len(audio) / 32000, Unit.REQUESTS: 1}))  # as if 16 kHz, 16-bit
        return audio.decode().strip()


class ScriptedSpeech(SpeechModel):
    """Records `text` as `OGG` followed by it; `failing` raises `ProviderError` instead."""

    name = "scripted"

    def __init__(self, *, failing: bool = False) -> None:
        self.failing = failing

    async def synthesize(self, text: str) -> bytes:
        if self.failing:
            raise ProviderError(self.name, "speech unavailable", transient=True)
        report(Usage({Unit.CHARACTERS: len(text), Unit.REQUESTS: 1}))
        return OGG + text.encode()


class TranscriptionModelContract:
    """Behaviour every `TranscriptionModel` adapter must show for recordings. Mix into a `Test…` class and implement
    `model()`, `recording()` and `unavailable_model()`."""

    def model(self) -> TranscriptionModel:
        raise NotImplementedError

    def recording(self) -> tuple[bytes, str, str]:
        """A recording, its media type, and a word that is said in it."""
        raise NotImplementedError

    def unavailable_model(self) -> TranscriptionModel:
        """The same adapter when its provider fails (bad key, unreachable endpoint…)."""
        raise NotImplementedError

    async def test_a_recording_reads_as_what_is_said_in_it(self) -> None:
        audio, media_type, word = self.recording()
        async with self.model() as model:
            text = await model.transcribe(audio, media_type)
        assert word.lower() in text.lower()
        assert text == text.strip()

    async def test_a_transcription_says_what_it_consumed(self) -> None:
        audio, media_type, _ = self.recording()
        async with self.model() as model:
            _, tally = await consumed(model.transcribe(audio, media_type))
        said(tally)

    async def test_provider_failure_is_a_provider_error(self) -> None:
        audio, media_type, _ = self.recording()
        async with self.unavailable_model() as model:
            try:
                await model.transcribe(audio, media_type)
            except ProviderError:
                return
        raise AssertionError("no ProviderError raised by an unavailable provider")


class SpeechModelContract:
    """Behaviour every `SpeechModel` adapter must show for recordings. Mix into a `Test…` class and implement
    `model()` and `unavailable_model()`."""

    def model(self) -> SpeechModel:
        raise NotImplementedError

    def unavailable_model(self) -> SpeechModel:
        raise NotImplementedError

    async def test_text_is_recorded_as_ogg(self) -> None:
        async with self.model() as model:
            audio = await model.synthesize("Bonjour, c'est un essai.")
        assert audio.startswith(OGG), "not an OGG recording, which messaging apps play as a voice message"

    async def test_speech_counts_the_characters_it_says(self) -> None:
        text = "Bonjour, c'est un essai."
        async with self.model() as model:
            _, tally = await consumed(model.synthesize(text))
        assert said(tally).units.get(Unit.CHARACTERS) == len(text)

    async def test_provider_failure_is_a_provider_error(self) -> None:
        async with self.unavailable_model() as model:
            try:
                await model.synthesize("Bonjour.")
            except ProviderError:
                return
        raise AssertionError("no ProviderError raised by an unavailable provider")


DEVIS = Attachment(kind=AttachmentKind.FILE, data=b"%PDF-1.7 devis", media_type="application/pdf", name="devis.pdf")
SONG = Attachment(kind=AttachmentKind.AUDIO, data=b"ID3 chanson", media_type="audio/mpeg", name="chanson.mp3")


async def _sent(platform: "Platform", count: int) -> None:
    """Wait until the bot sent `count` files."""
    for _ in range(500):
        if len(platform.files()) >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"the bot sent {platform.files()!r}, not {count} files")


class MessagingChannelContract:
    """Behaviour every messaging channel (Telegram, and those to come) must show with files. Mix into a `Test…` class
    and implement `serving(assistant)`: an async context that serves the channel against a stand-in for its
    platform, and yields a `Platform` driving that stand-in."""

    def serving(self, assistant: Assistant) -> "contextlib.AbstractAsyncContextManager[Platform]":
        raise NotImplementedError

    async def test_a_file_reaches_the_assistant_downloaded_with_its_kind(self) -> None:
        assistant = ScriptedAssistant(lambda message: "vu")
        photo = Attachment(kind=AttachmentKind.IMAGE, data=b"jpeg", media_type="image/jpeg")
        async with self.serving(assistant) as platform:
            await platform.send("la facture", photo)
            await platform.answered(1)
        [message] = assistant.messages
        assert message.text == "la facture"
        assert [(a.kind, a.data, a.media_type) for a in message.attachments] == [
            (photo.kind, photo.data, photo.media_type)
        ]

    async def test_a_message_reaches_the_assistant_while_the_answer_before_is_written_and_answers_keep_their_order(
        self,
    ) -> None:
        """Handed over at once, so that it may interrupt the answer being written (`Assistant.respond`); a quick answer
        to it still goes out after the slow one before."""
        long = "Une longue réponse écrite mot à mot"
        assistant = ScriptedAssistant(lambda message: long if message.text == "un" else "Court.", word_delay_s=0.05)
        async with self.serving(assistant) as platform:
            await platform.send("un")
            await platform.send("deux")
            for _ in range(100):
                if len(assistant.messages) == 2:
                    break
                await asyncio.sleep(0.01)
            assert ([m.text for m in assistant.messages], platform.texts()) == (["un", "deux"], []), "both, at once"
            await platform.answered(2)
            assert platform.texts() == [long, "Court."]

    async def test_a_document_or_an_audio_file_made_for_an_answer_goes_with_it_by_its_name(self) -> None:
        assistant = ScriptedAssistant(lambda message: "Voici le devis corrigé.", files=(DEVIS, SONG))
        async with self.serving(assistant) as platform:
            await platform.send("le devis ?")
            await _sent(platform, 2)
            assert {AttachmentKind.FILE, AttachmentKind.AUDIO} <= platform.channel.sends
            assert sorted(platform.files()) == [("chanson.mp3", SONG.data), ("devis.pdf", DEVIS.data)]

    async def test_a_document_goes_with_a_message_nestor_sends_by_itself(self) -> None:
        async with self.serving(ScriptedAssistant(lambda message: "")) as platform:
            await platform.channel.send(platform.address, "Le devis corrigé est prêt.", Medium.WRITTEN, (DEVIS,))
            await _sent(platform, 1)
            assert platform.files() == [("devis.pdf", DEVIS.data)]

    async def test_a_question_said_to_someone_known_to_be_there_is_written_as_any_other(self) -> None:
        """`listen` is for a spoken channel, which may hear the room for the answer: a written one ignores it."""
        async with self.serving(ScriptedAssistant(lambda message: "")) as platform:
            await platform.channel.send(
                platform.address, "Tu as pris ton médicament ?", Medium.WRITTEN, (), listen=True
            )
            await platform.answered(1)
            assert platform.texts() == ["Tu as pris ton médicament ?"]

    async def test_a_voice_message_is_answered_with_one_when_the_assistant_has_a_voice(self) -> None:
        note = Attachment(kind=AttachmentKind.VOICE, data=b"opus", media_type="audio/ogg")
        for speaks in (True, False):
            assistant = ScriptedAssistant(lambda message: "Noté.", speaks=speaks)
            async with self.serving(assistant) as platform:
                await platform.send("", note)
                await platform.answered(1)
                voices, texts = platform.voices(), platform.texts()
            if speaks and AttachmentKind.VOICE in platform.channel.sends:
                assert voices == [OGG + b"Not\xc3\xa9."], "the answer, recorded"
            else:
                assert (voices, texts) == ([], ["Noté."]), "without a voice to send, the answer is written"

    async def test_files_the_platform_refuses_are_left_out_and_the_text_goes_once(self) -> None:
        note = Attachment(kind=AttachmentKind.VOICE, data=b"opus", media_type="audio/ogg")
        async with self.serving(ScriptedAssistant(lambda message: "Noté.", speaks=True)) as platform:
            platform.refuse_files()
            await platform.channel.send(platform.address, "Le devis.", Medium.WRITTEN, (DEVIS,))
            await platform.channel.send(platform.address, "Le devis et ta chanson.", Medium.WRITTEN, (DEVIS, SONG))
            await platform.send("", note)
            await platform.answered(3)
            assert platform.texts() == ["Le devis.", "Le devis et ta chanson.", "Noté."], "without raising, once"
            assert (platform.files(), platform.voices()) == ([], [])


class Platform:
    """The stand-in for a messaging platform a `MessagingChannelContract` drives: someone of the household writes,
    and what the bot sent is read back. `channel` is the channel it serves; `address`, where that person is on it."""

    channel: Channel
    address: Address

    async def send(self, text: str, *attachments: Attachment) -> None:
        raise NotImplementedError

    async def answered(self, count: int) -> None:
        """Wait until the bot sent `count` answers (texts and voice messages)."""
        raise NotImplementedError

    def texts(self) -> list[str]:
        raise NotImplementedError

    def voices(self) -> list[bytes]:
        raise NotImplementedError

    def refuse_files(self) -> None:
        """From now on, the platform refuses every file the bot sends (as one over its size limit), voice messages
        included."""
        raise NotImplementedError

    def files(self) -> list[tuple[str | None, bytes]]:
        """What the bot sent as files other than voice messages (pictures, documents, audio files): the name the
        person sees, if the platform shows one, and the content."""
        raise NotImplementedError
