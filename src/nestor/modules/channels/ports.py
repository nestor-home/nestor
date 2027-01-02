"""Channels: every way to reach the assistant (voice, messaging apps, web) behind one port.

A channel turns platform traffic into `InboundMessage`s, lets the `Assistant` answer, and delivers
the answer back. Voice is a channel too: a realtime voice pipeline, a hosted voice framework or a
speech-to-speech model each implement `Channel`, so every channel reaches the same assistant.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from nestor.core import Component, ContractError, Model, ModelType, PersonId
from nestor.core.i18n import Locale
from nestor.modules.channels.types import (
    LONGEST_SILENCE_S,
    SENDS,
    Address,
    Attachment,
    AttachmentKind,
    InboundMessage,
    Medium,
    Sender,
    Signal,
    Surface,
    Working,
)
from nestor.modules.identity import Heard

if TYPE_CHECKING:  # the tools import the channels' types
    from nestor.modules.cognition.tools import ToolProvider


@dataclass(frozen=True, slots=True)
class Answer:
    """A complete message of a reply, with what goes with it: its recording, when the answer goes back as a voice
    message, and the files made for it. `last`: no other message follows in this turn, so a screen can stop showing
    that the assistant is still at work."""

    text: str
    attachments: tuple[Attachment, ...] = ()
    last: bool = True

    @property
    def voice(self) -> Attachment | None:
        """Its recording, to send as a voice message in place of the text."""
        return next((a for a in self.attachments if a.kind is AttachmentKind.VOICE), None)

    @property
    def files(self) -> tuple[Attachment, ...]:
        """What goes with it other than its recording: pictures, documents, audio files."""
        return tuple(a for a in self.attachments if a.kind is not AttachmentKind.VOICE)


class Reply(ABC):
    """An answer, in one or more messages: the assistant ends a message when it stops to act and starts another once it
    knows more ("Je regarde.", then the result).

    Each message comes whole once it is complete (`Answer`). A spoken reply also gives its words as they are written,
    before the `Answer` that ends each message, for a voice to speak them at once: `speech()` reads them so and, if the
    user cuts in, the channel calls `interrupt` with what was actually heard so that the assistant remembers only that
    part. A written reply never does: nothing of a message shows before it is sent, as on a messaging app.

    Between them come the signals of the turn (`Signal`), for the surface to show without a word: heard (at once,
    and again when the first words are slow), done (a quick action, and nothing is said of it), failed (no answer
    could be written). A surface that shows none ignores them. So too each tool the assistant begins to use
    (`Working`), for a surface that shows what it is at.

    A provisional reply (`Assistant.respond`) starts unconfirmed (`confirmed` false): `confirm` and `drop` keep where
    it stands, and call `_on_confirm` and `_on_drop` for what an implementation does then.
    """

    @abstractmethod
    def __aiter__(self) -> AsyncIterator[str | Answer | Signal | Working]:
        """Each message whole once complete, the words of a spoken one as they are written before it, the turn's
        signals and the tools it begins to use where they happen."""

    @abstractmethod
    async def interrupt(self, heard: str) -> None:
        """Stop the answer. Spoken, `heard` is the part the user received before cutting in; written, the messages
        already given stand whole and the one being written is abandoned, a tool call running going to its end."""

    async def close(self) -> None:
        """Nobody will read it (its channel closes, its client left before reading): it stops at once, whatever it was
        doing, and nothing more of it happens but the action it was at, which goes to its end. Reading it to its end,
        or going away while reading it, closes it too. Nothing to do for a reply that does nothing until it is read."""
        return

    confirmed: bool = True  # an ordinary reply is; a provisional one once `confirm` is called
    dropped: bool = False  # a provisional reply `drop` was called on

    async def continued(self, message: InboundMessage) -> "Reply | None":
        """More was said aloud, `message`, before anything of this answer was heard. Said to the assistant, the reply
        returned takes this one's place, which the channel stops reading and never interrupts: it answers both in the
        same turn, this one leaving nothing of itself in the conversation; or, when this one already acted, what it did
        stands and goes to its end, and the other answers `message` after it. `None`: `message` was not said to the
        assistant, which keeps it without an answer, and this one goes on. Only for the confirmed reply to a spoken
        message, where the channel speaks it."""
        raise NotImplementedError

    async def recognised(self) -> bool:
        """Whether what a provisional reply answers was recognised as an action to do, once known: evidence that the
        message is complete as it stands, whatever follows it. Never for one heard aside; false once dropped."""
        return False

    async def confirm(self) -> None:
        """The message a provisional reply answers is complete (`Assistant.respond`): it goes on as an ordinary reply,
        heard at once, with what it wrote so far. Nothing to do for an ordinary reply; twice is once."""
        if self.confirmed:
            return
        if self.dropped:
            raise ContractError("a dropped reply cannot be confirmed")
        self.confirmed = True
        await self._on_confirm()

    async def drop(self) -> None:
        """The message a provisional reply answers was not complete after all, or not what the person said: it stops,
        leaving nothing in the conversation (only what its model calls cost is recorded). Only before `confirm`; twice
        is once."""
        if self.confirmed:
            raise ContractError("a confirmed reply is interrupted, not dropped")
        if self.dropped:
            return
        self.dropped = True
        await self._on_drop()

    async def _on_confirm(self) -> None:
        """What a provisional reply does once confirmed: let out what it held back."""
        return

    async def _on_drop(self) -> None:
        """What a provisional reply does once dropped: stop."""
        return

    async def answers(self) -> AsyncIterator[Answer | Signal]:
        """Each complete message with its attachments, as soon as it ends, and the signals where they happen."""
        async for part in self:
            if isinstance(part, Answer | Signal):
                yield part

    async def speech(self) -> AsyncIterator[str | Signal]:
        """The words of a spoken reply as one continuous text, a space between two messages, and the signals where
        they happen."""
        ended, last = False, ""
        async for part in self:
            if isinstance(part, Working):
                continue
            if isinstance(part, Signal):
                yield part
                continue
            if isinstance(part, Answer):
                ended = bool(last)
                continue
            if ended and not last[-1:].isspace() and not part[:1].isspace():
                part = f" {part}"
            ended, last = False, part
            yield part

    async def collect(self) -> tuple[str, ...]:
        """The text of each message."""
        return tuple([answer.text async for answer in self.answers() if isinstance(answer, Answer)])


class Assistant(ABC):
    """What channels see of Nestor: one assistant, whatever the channel."""

    @abstractmethod
    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        """The household member behind an account; `None` means a stranger, whom channels drop. A shared device
        asks nothing: it serves whoever is there (`InboundMessage.sender` is `None`)."""

    @abstractmethod
    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        """The reply to `message`. `provisional`: the message may not be complete yet (a voice that paused, as LiveKit
        and Pipecat anticipate a turn): the reply prepares everything and starts its model, but nothing comes out of it
        until `Reply.confirm` (no word, no signal, no tool call, nothing in the conversation); `Reply.drop` abandons
        it. An interruption before `confirm` drops it.

        A written message takes over from the answers to the messages before it in its session, once it is taken (in
        the order `respond` was called): their messages already given stay, the one they were writing is abandoned, and
        this reply answers them all. A message taken already (`InboundMessage.id`, a page that sent it again) is not
        taken twice: its reply ends at once, without a word. So a written channel calls `respond` for each message as
        soon as it comes, in the order they came, and delivers the replies in that order."""

    async def react(self, address: Address, message: str, emoji: str | None, person: PersonId | None) -> None:
        """`person` (the assistant itself: `None`) reacted to the message `message` at `address` with `emoji`, as on a
        messaging app; `None` takes their reaction away. Kept for the next turn, never answered. An assistant that
        keeps no reactions ignores them."""
        return

    def anticipate(self, message: InboundMessage) -> None:
        """`message` is about to be answered, once something else is known (who said it, from their voice): start
        what does not depend on it, so that `respond` finds it ready. Returns at once; nothing by default."""
        return

    @property
    def voice_wait_s(self) -> float | None:
        """How long a turn may wait for its voice to be recognised; `None` when voices are not, and a voice
        channel need not hand any speech to `hear`."""
        return None

    async def hear(self, address: Address, audio: bytes) -> Heard | None:
        """Who said `audio` (16-bit mono PCM at 16 kHz) at `address`, as far as their voice tells; `None` without
        recognition. Called as soon as the speech ends, while it is transcribed, so that the turn does not wait for
        it."""
        return None


class Channel(Component, ABC):
    """Contract:
    - `serve` receives messages until the channel is closed and answers each one through the assistant;
      when it raises, Nestor logs it and calls `serve` again after a pause, so it must be callable again;
    - `send` delivers an unprompted message (task result, initiative) through one of its `media` and
      raises `ProviderError` when it cannot: aloud with nobody connected, for instance;
    - senders the channel cannot authenticate are dropped before reaching the assistant, unless it is a shared
      device that vouches for its place only (`sender=None`);
    - `conversation_ends_after_s` is how long a conversation on it lasts without a turn: what each
      turn's medium suggests, unless its configuration says otherwise;
    - `surface` is cheap and never raises: the agent reads it for every turn; it lists the `signals` the channel
      shows of a reply (`Reply`), and only those: a channel ignores the others. A channel of devices describes the one
      a turn came from (`InboundMessage.device`), which shows its signals;
    - files sent with a message reach the assistant as `InboundMessage.attachments`, downloaded; one it cannot fetch
      is left out, and a message left with nothing is answered with an excuse rather than dropped;
    - `sends` are the attachments it can deliver, and the only ones it is given: one that sends `VOICE` sends a
      message's recording (`Answer.voice`) as a voice message, and writes the text when there is none;
    - a file the platform refuses (too large, a type it does not take), a recording too, is logged and left out,
      the text going without it: `send` raises only when the text itself could not go, so that a retry elsewhere
      never says it twice;
    - `tool_providers` are its own tools (a device's gestures, closing a spoken conversation): the toolbox offers them
      only in the turns of its own addresses, so a provider never checks where it is called from;
    - one that `reacts` shows reactions under messages, as a messaging app does: the assistant reacts to a person's
      message there (`react`), with a tool the toolbox offers in its turns only.
    """

    media: frozenset[Medium] = frozenset({Medium.WRITTEN})  # how its turns can travel
    sends: frozenset[AttachmentKind] = frozenset()  # the attachments it can deliver
    signals: frozenset[Signal] = frozenset()  # what it shows of a reply without a word
    style: str = ""  # how to write for this channel (e.g. expression tags the voice understands)
    reacts: bool = False  # it shows reactions under messages (`react`)

    def __init__(self, channel_id: str, *, conversation_ends_after_s: float | None = None) -> None:
        if conversation_ends_after_s is not None and not 0 < conversation_ends_after_s <= LONGEST_SILENCE_S:
            raise ContractError(f"a conversation lasts from 0 to {LONGEST_SILENCE_S:g} s without a turn")
        self.channel_id = channel_id
        self._conversation_ends_after_s = conversation_ends_after_s

    @property
    def conversation_ends_after_s(self) -> float | None:
        """The silence after which the next turn opens a new conversation, when configured; otherwise
        each turn's medium decides."""
        return self._conversation_ends_after_s

    @property
    def spoken(self) -> bool:
        """Whether it can be heard in rooms."""
        return Medium.SPOKEN in self.media

    @abstractmethod
    async def serve(self, assistant: Assistant) -> None: ...

    def tool_providers(self) -> "Sequence[ToolProvider]":
        """Its own tools, offered in its turns only (`Toolbox`); none by default. Read once, when the toolbox is
        built."""
        return ()

    async def react(self, to: Address, message: str, emoji: str) -> None:
        """The assistant reacts to the message `message` at `to` with `emoji`, in place of its reaction there if it had
        one; only on a channel that `reacts`."""
        raise ContractError(f"channel {self.channel_id!r} shows no reactions")

    @abstractmethod
    async def send(
        self, to: Address, text: str, medium: Medium, attachments: tuple[Attachment, ...], *, listen: bool = False
    ) -> None:
        """Send `text` by itself (a notification, a message to pass on) with `attachments` of the kinds it `sends`.
        `listen`: said aloud to the person known to be there, so a spoken channel may hear the room for the answer to a
        question it ends with; a written channel ignores it."""

    def surface(self, address: Address, medium: Medium, device: str | None = None) -> Surface:
        """Where the assistant speaks at `address` through `medium`, for the agent: by default the channel itself, and
        what it sends besides words. A channel of devices tells which device (`device`, the one a turn came from; all
        those at the address otherwise), where, and how it stands now."""
        return Surface(
            name=self.channel_id,
            medium=medium,
            abilities=tuple(SENDS[kind] for kind in AttachmentKind if kind in self.sends),
            signals=self.signals,
            style=self.style,
            sends=self.sends,
            reacts=self.reacts,
            conversation_ends_after_s=self.conversation_ends_after_s,
        )

    @property
    def rooms(self) -> frozenset[str]:
        """Rooms (home area ids) where a spoken channel can be heard right now: its satellites' rooms."""
        return frozenset()

    def reachable(self, to: Address, medium: Medium) -> bool:
        """Whether `send` can deliver through `medium` now (aloud needs someone connected). Cheap;
        `send` may still fail."""
        return self.serves(to, medium)

    def serves(self, to: Address, medium: Medium) -> bool:
        """Whether `to` is on this channel, through one of its `media`."""
        return to.channel == self.channel_id and medium in self.media

    def check_serves(self, to: Address, medium: Medium) -> None:
        """What `send` checks first: a `ContractError` for an address it does not serve."""
        if not self.serves(to, medium):
            raise ContractError(f"{to} is not on channel {self.channel_id!r} {medium}")


class ReadMarks(Component, ABC):
    """How far each account has read its thread on the web, as a position of the journal; kept outside it, as seeing a
    message is not an effect of Nestor's. Contract (checked by `nestor.testing.channels.ReadMarksContract`): `mark`
    keeps the furthest position per account, an earlier one never moves it back, and returns the position kept; `seen`
    is 0 for an account never marked."""

    @abstractmethod
    async def mark(self, account_id: str, position: int) -> int: ...

    @abstractmethod
    async def seen(self, account_id: str) -> int: ...


class Surfaces(Protocol):
    """Where the assistant speaks at an address, through a medium, on a device of it (`Channel.surface`)."""

    def __call__(self, address: Address, medium: Medium, device: str | None = None) -> Surface: ...


def surfaces(channels: Iterable[Channel] = ()) -> Surfaces:
    """Where the assistant speaks at an address, through a medium, on a device of it: as its channel describes it
    (`Channel.surface`), bare for a channel no longer configured (an old conversation of the journal)."""
    by_id = {channel.channel_id: channel for channel in channels}

    def surface(address: Address, medium: Medium, device: str | None = None) -> Surface:
        found = by_id.get(address.channel)
        return found.surface(address, medium, device) if found else Surface.bare(address, medium)

    return surface


class TranscriptionModel(Model, ABC):
    """Turns a person's speech into text (speech to text): a recording, and live speech for the voice.

    How it streams (a realtime pipeline, its frames and timings) is the voice adapter's business: an implementation
    also gives that adapter what it runs. The core transcribes recordings (a voice message) through `transcribe`.

    It is built with the household's languages (`Services.languages`, its own first, `languages`) and hears speech
    among them, never among all it knows; one that cannot keep to them has none, and says so in its plugin's card.

    Contract (checked by `nestor.testing.channels.TranscriptionModelContract`): `transcribe` returns what was said,
    stripped, empty when nothing was; a provider failure raises `ProviderError`, never a vendor exception.
    """

    type = ModelType.TRANSCRIPTION
    languages: tuple[Locale, ...]

    def __init__(self, languages: tuple[Locale, ...] = ()) -> None:
        self.languages = languages

    @abstractmethod
    async def transcribe(self, audio: bytes, media_type: str) -> str:
        """What is said in a recording (`media_type` such as `audio/ogg`)."""


class SpeechModel(Model, ABC):
    """Gives the assistant its voice: turns what it says into speech, as it is written (text to speech), and records
    voice messages (`synthesize`). Like `TranscriptionModel`, it gives the voice adapter what it runs.

    Contract (checked by `nestor.testing.channels.SpeechModelContract`): `synthesize` returns an OGG/Opus recording,
    what messaging apps play as a voice message; a provider failure raises `ProviderError`.
    """

    type = ModelType.SPEECH

    @abstractmethod
    async def synthesize(self, text: str) -> bytes:
        """`text` recorded in this voice, as OGG/Opus (`audio/ogg`)."""
