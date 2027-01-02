"""The central agent: one assistant behind every channel.

For each message it builds the instructions (persona, the turn's situation: where it speaks, who speaks, who is home
and its other conversations, then context from other modules), replays the recent history from the journal, streams
the model's answer and runs the tools it calls, round after round. Everything observable goes to the journal.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from nestor.core import Component, ContractError, PersonId, ProviderError, new_id, shorten, utc_now
from nestor.core.i18n import Locale, language_of
from nestor.modules.channels import (
    Address,
    Answer,
    Assistant,
    AttachmentKind,
    Exchange,
    InboundMessage,
    Medium,
    Reply,
    Sender,
    Signal,
    Surface,
    Surfaces,
    Working,
)
from nestor.modules.channels import surfaces as surfaces_of
from nestor.modules.channels.sentences import asks, past_a_sentence
from nestor.modules.cognition.model import (
    Document,
    Image,
    LanguageModel,
    Message,
    ModelRequest,
    Role,
    TextDelta,
    ToolCall,
    ToolCallRequested,
)
from nestor.modules.cognition.tools import Called, Toolbox, ToolContext
from nestor.modules.conversation.addressed import Addressed, AddressedCheck
from nestor.modules.conversation.attachments import Attachments
from nestor.modules.conversation.conversations import (
    IMAGES,
    SHOWN_BYTES,
    SOURCE,
    Conversations,
    Reaction,
    Turn,
    to_show,
)
from nestor.modules.conversation.events import AssistantTurn, MessageReacted, UserTurn
from nestor.modules.conversation.history import (
    QUOTE_CHARS,
    Shown,
    notification_message,
    seen_attached,
    tool_message,
    user_message,
)
from nestor.modules.conversation.mentions import Mentions
from nestor.modules.conversation.persona import (
    ALREADY_TOLD,
    FILES_GO,
    MUST_TELL,
    OVERHEARD,
    REACTED,
    VOICE_ANSWER,
    Instructions,
    Persona,
)
from nestor.modules.conversation.ports import ContextProvider, Layer, LocalCommands, TurnContext, WhoIsHome
from nestor.modules.conversation.speakers import Speakers
from nestor.modules.conversation.types import (
    SILENT,
    Attached,
    Elsewhere,
    Handled,
    LocalAnswer,
    Mentioned,
    Notification,
    Outgoing,
    Passed,
    Recognised,
    ReplyPhase,
    Situation,
    silenced,
)
from nestor.modules.household import Household, Person
from nestor.modules.identity import Heard, Speaker
from nestor.modules.journal import FileRef, Journal
from nestor.modules.usage import CallPurpose, PromptShape, attribute, attributed

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Draft:
    """An answer to a notification, to deliver: its words, the files that go with it (kept), and whether it goes as a
    voice message, the person speaking by voice message in that conversation."""

    text: str
    files: tuple[FileRef, ...] = ()
    voiced: bool = False


@dataclass(frozen=True, slots=True)
class Silence:
    """The answer to a notification with nothing to tell (`SILENT`): nothing to send, and why."""

    reason: str = ""


TOLD_CHARS = 1_500  # of each answer of a thread read back
SAID_MESSAGES = 3  # the person's messages a turn looks things up with, as NVIDIA's RAG concatenates them


@dataclass(frozen=True, slots=True)
class ModelChoice:
    """The model that answers in each medium: the voice needs its first words fast, writing allows more."""

    spoken: LanguageModel
    written: LanguageModel

    @classmethod
    def single(cls, model: LanguageModel) -> "ModelChoice":
        return cls(spoken=model, written=model)

    def of(self, medium: Medium) -> LanguageModel:
        return self.spoken if medium is Medium.SPOKEN else self.written

    def distinct(self) -> tuple[LanguageModel, ...]:
        return (self.spoken,) if self.spoken is self.written else (self.spoken, self.written)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentSettings:
    max_tool_rounds: int = 6
    history_events: int = 60  # the latest events of a session a turn reads its conversation from
    # a conversation whose events since its summary pass this many is summed up again, in the background
    # (`Compaction`); below `history_events` by more than a turn, so that a summary that keeps up leaves nothing out
    compact_after_events: int = 40
    compact_keeps_events: int = 16  # what stays word for word: the latest turns, a person's first, this many events
    # how long a turn waits for a tool before it goes on in the background: a voice cannot stay silent long
    spoken_tool_wait_s: float = 3.0
    written_tool_wait_s: float = 20.0
    tool_quiet_s: float = 1.0  # aloud, tools slower than this let the model say what it wrote beside them
    addressed_wait_s: float = 1.0  # past this, words heard aside count as said to the assistant (`agent.addressed`)

    def tool_wait_s(self, medium: Medium) -> float:
        return self.spoken_tool_wait_s if medium is Medium.SPOKEN else self.written_tool_wait_s


class LiveReplies:
    """The replies being produced right now and where each stands: those to people's messages by session, in the
    order they came (`Agent.respond`), and Nestor's drafts. Listeners are called on every change of where one stands,
    synchronously: they must only take note (what the agent is doing is read from here)."""

    def __init__(self) -> None:
        self._replies: dict[AgentReply, ReplyPhase | None] = {}  # in the order they came; no phase until begun
        self._listeners: list[Callable[[], object]] = []

    def phases(self) -> tuple[ReplyPhase, ...]:
        return tuple(phase for phase in self._replies.values() if phase is not None)

    def listen(self, listener: Callable[[], object]) -> Callable[[], None]:
        """Call `listener` on every change; returns what stops it."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def came(self, reply: "AgentReply") -> "AgentReply | None":
        """`reply` to a message came: the reply to the message before it in its session, still there, if any."""
        earlier = next((r for r in reversed(self._replies) if r.session == reply.session), None)
        self._replies[reply] = None
        return earlier

    def before(self, reply: "AgentReply") -> list["AgentReply"]:
        """The replies to the messages that came before `reply`'s in its session, still there."""
        earlier = []
        for other in self._replies:
            if other is reply:
                return earlier
            if other.session == reply.session:
                earlier.append(other)
        return earlier

    def set(self, reply: "AgentReply", phase: ReplyPhase | None) -> None:
        """`reply` is now in `phase`; `None` once it is over."""
        before = self._replies.pop(reply, None) if phase is None else self._replies.get(reply)
        if phase is not None:
            self._replies[reply] = phase
        if before is not phase:
            for listener in tuple(self._listeners):
                listener()


class Agent(Assistant, Component):
    name = "agent"

    def __init__(
        self,
        *,
        models: ModelChoice,
        persona: Persona,
        journal: Journal,
        household: Household,
        toolbox: Toolbox,
        surfaces: Surfaces | None = None,
        presence: WhoIsHome | None = None,
        context: Iterable[ContextProvider] = (),
        speakers: Speakers | None = None,
        mentions: Mentions | None = None,
        attachments: Attachments,
        settings: AgentSettings | None = None,
        commands: LocalCommands | None = None,
        addressed: LanguageModel | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """`surfaces` tells where the assistant speaks at an address, through a medium, on the device a turn came from
        (`Channel.surface`; bare without it); `presence`
        who of the household is home. `speakers` tells who speaks on shared devices (with recognised voices when it has
        them); its tools belong in `toolbox`. `mentions` finds what a message names with
        `@`. `attachments` keeps the files sent with messages and records answers to voice messages. `commands`, the
        home system's own assistant, handles first the requests it serves. `addressed` decides whether what is heard
        aside was said to the assistant, while the answer is written, which waits for it (`AddressedCheck`)."""
        self.models, self.persona, self.journal, self.clock = models, persona, journal, clock
        self.surfaces, self.presence = surfaces or surfaces_of(), presence
        self.conversations = Conversations(
            journal,
            ends_after_s=lambda address, medium: self.surfaces(address, medium).ends_after_s,
            languages=persona.languages,
            clock=clock,
        )
        self.household, self.toolbox = household, toolbox
        self.speakers = speakers or Speakers(journal, household)
        self.mentions = mentions or Mentions()
        # what people name: the agent's own concern, on every turn
        self._context = (self.mentions, *context)
        self.attachments = attachments
        self.settings = settings or AgentSettings()
        self.commands = commands
        self.addressed = (
            AddressedCheck(addressed, assistant=persona.name, wait_s=self.settings.addressed_wait_s)
            if addressed is not None
            else None
        )
        self.replies = LiveReplies()  # what it is answering right now
        self._going_on: set[asyncio.Task[Any]] = set()  # a turn's head start, and the home's actions, to their end

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        person = self.household.identify(address.channel, sender)
        return person.id if person else None

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        return AgentReply(self, message.address, message.medium, message, provisional=provisional)

    async def react(self, address: Address, message: str, emoji: str | None, person: PersonId | None) -> None:
        await self.journal.publish(
            MessageReacted(
                source=SOURCE, session=address.session, address=address, message=message, emoji=emoji, person=person
            )
        )

    def anticipate(self, message: InboundMessage) -> None:
        """What the turn of `message` will look things up with is known before its speaker: the modules start on it."""
        self.to_its_end(self._anticipate(message), name=f"anticipate {message.address}")

    async def close(self) -> None:
        """Stop what no turn waits for any more."""
        for task in (going_on := tuple(self._going_on)):
            task.cancel()
        await asyncio.gather(*going_on, return_exceptions=True)

    def to_its_end[T](self, work: Coroutine[Any, Any, T], *, name: str) -> asyncio.Task[T]:
        """Run `work` whatever becomes of the turn that asked for it."""
        task = asyncio.create_task(work, name=name)
        self._going_on.add(task)
        task.add_done_callback(self._going_on.discard)
        return task

    async def _anticipate(self, message: InboundMessage) -> None:
        address = message.address
        with attributed(purpose=CallPurpose.TURN, channel=address.channel, session=address.session):
            try:
                conversation = await self.conversations.current(address, message.medium)
                if said := await self.said(address, conversation, message.text):
                    await asyncio.gather(*(p.anticipate(said) for p in self._context))
            except Exception:  # only a head start: the turn does it all again if need be
                logger.exception("could not anticipate the turn in %s", address)

    async def overheard(self, message: InboundMessage) -> None:
        """Keep `message`, found not said to the assistant, in a turn of its own it does not answer."""
        address = message.address
        speaker = await self.speakers.of(message, await self.conversations.current(address, message.medium))
        turn = await self.conversations.turn(address, message.medium)
        await turn.said(message.text, message.medium, speaker, language=message.language, message_id=message.id)
        await turn.withheld(checked=True)
        turn.end()

    async def said(
        self, address: Address, conversation: str | None, new: str, *, besides: str | None = None
    ) -> str | None:
        """What a turn looks things up with: the words that opened the conversation's latest turns, the last being
        `new`, those opening this turn, not read from the conversation (turn `besides` is left out: it may be written
        meanwhile)."""
        earlier = await self.conversations.opened(address, conversation, limit=SAID_MESSAGES, besides=besides)
        return " ".join([text for text in (*earlier, new.strip()) if text][-SAID_MESSAGES:]) or None

    @property
    def voice_wait_s(self) -> float | None:
        return self.speakers.wait_s if self.speakers.voices is not None else None

    async def hear(self, address: Address, audio: bytes) -> Heard | None:
        if self.speakers.voices is None:
            return None
        # who is speaking, for the turn their words open there
        with attributed(purpose=CallPurpose.TURN, channel=address.channel, session=address.session):
            return await self.speakers.voices.hear(audio)

    async def compose(
        self, address: Address, person: Person | None, notification: Notification, medium: Medium
    ) -> Draft | Silence:
        """The answer to a notification (a task's result, an alert, a message to pass on) for this conversation, to be
        delivered through `medium` to `person`: a draft, in the persona's voice and with the conversation's
        history, the model's final words only (what it wrote before calling tools is left out), with the files that
        go with it (the notification's, and what tools made meanwhile). `Silence`: it chose to tell nothing, opening
        its answer with `SILENT` and the reason (a closing `SILENT` after real words is dropped from them).
        Nothing is logged until it is delivered (`delivered`): a message that could not go out was never said.
        Raises `ProviderError` when the model cannot write it, or wrote nothing: only a choice is silence."""
        reply = AgentReply(self, address, medium, notification, person=person)
        await reply.collect()
        final, reason = silenced(reply._final.strip())
        if reason is not None:
            return Silence(reason)
        if not final:
            raise ProviderError("model", "wrote nothing for a notification", transient=True)
        return Draft(final, (*notification.files, *reply._made), voiced=reply._voiced)

    async def delivered(
        self,
        address: Address,
        person: Person | None,
        notification: Notification,
        medium: Medium,
        text: str,
        files: tuple[Attached, ...] = (),
    ) -> Exchange:
        """Record a composed answer once sent, with the `files` that went with it: the notification opens a turn of
        the conversation, as a person's message would, and the answer follows it. Replies to it later see both."""
        turn = await self.conversations.turn(address, medium)
        await turn.notified(notification, person.id if person else None)
        await turn.answered(text, attachments=files)
        turn.end()
        return turn.exchange

    async def situation(
        self,
        address: Address,
        surface: Surface,
        speaker: Speaker,
        *,
        unprompted: bool = False,
        told: Person | None = None,
        language: Locale | None = None,
    ) -> Situation:
        """Where the assistant speaks this turn and who is there: on `surface`, to `speaker`, or by itself
        (`unprompted`) for `told`; who is home, as this speaker may be told (`presence`); its other open
        conversations, whom they are with named only to someone known for sure (they tell where people are); the
        language it speaks in, when aloud: `language` when the turn knows it, its conversation's otherwise."""
        person = self.household.person(speaker.person) if speaker.person else None
        known = speaker.person if speaker.private else None
        home = self.presence.told(known) if self.presence else None
        elsewhere = tuple(
            Elsewhere(
                surface=self.surfaces(o.address, o.medium),
                people=tuple(
                    dict.fromkeys(self.household.name_of(p, "someone") if known and p else "someone" for p in o.people)
                ),
                last=o.last,
            )
            for o in await self.conversations.ongoing(besides=address)
        )
        if surface.medium is not Medium.SPOKEN:
            language = None
        elif language is None:
            language = await self.conversations.language(address, surface.medium)
        return Situation(
            surface=surface,
            speaker=speaker,
            person=person,
            unprompted=unprompted,
            told=told,
            home=home,
            elsewhere=elsewhere,
            language=language,
        )

    async def instructions(
        self,
        address: Address,
        surface: Surface,
        speaker: Speaker,
        said: str | None,
        *,
        unprompted: bool = False,
        told: Person | None = None,
        mentions: tuple[Mentioned, ...] = (),
        language: Locale | None = None,
    ) -> Instructions:
        """The instructions of a turn at `address`, in its situation (`situation`, spoken in `language`); `said`: what
        it looks things up with; `mentions`: what the person's message names. The situation is read while the modules
        look things up."""
        person = self.household.person(speaker.person) if speaker.person else None
        turn = TurnContext(person=person, speaker=speaker, address=address, said=said, mentions=mentions)
        situation, sections = await asyncio.gather(
            self.situation(address, surface, speaker, unprompted=unprompted, told=told, language=language),
            asyncio.gather(*(p.context(turn) for p in self._context)),
        )
        return self.persona.instructions(
            situation=situation,
            now=self.clock(),
            guidance=tuple(g for g in (*(p.guidance() for p in self._context), self.toolbox.guidance()) if g),
            people=self.household.people,
            household=tuple(text for found in sections if (text := found.get(Layer.HOUSEHOLD))),
            turn=tuple(text for found in sections if (text := found.get(Layer.TURN))),
        )


@dataclass(frozen=True, slots=True)
class _Said:
    """A person's message, as it is read: their words, and the files that came with them, kept."""

    words: str
    files: tuple[Attached, ...]


class _Hold(StrEnum):
    """What holds a reply back besides a message that may not be complete (`Reply.confirmed`): while one does, nothing
    it writes comes out, nothing it does is the conversation's."""

    HOME = "home"  # the home system's own assistant may do what it asks, without a word
    ADDRESSED = "addressed"  # what was heard aside may not have been said to the assistant (`AddressedCheck`)


class _Superseded(Exception):
    """A newer message took over the answer (or the person stopped it): no round of the model goes on."""


class AgentReply(Reply):
    """One answer to what opens a turn: a person's message, or a notification of Nestor's. Produced in the background
    from the moment it is asked for, and read through a queue so that a channel can interrupt it from another task at
    any time; a reader that goes away stops it, before what it uses closes.

    A person's message is taken first, in the order the messages of its session came (`Agent.respond`): read (who
    said it, its files kept, what it names), then written in the journal once it is known complete, which opens its
    turn; a message taken already under its id (sent again) is not taken twice, and its reply ends without a word. The
    answer is written after the turn in progress in the session, if any (`Conversations.free`): from the conversation
    as the journal has it then, the person's message last.

    The answer to a message is the conversation's as it goes: each round of the model that writes something is a message
    of its own, logged as soon as it ends with its files, before the tools it asked for run, so the journal keeps the
    order the user saw. A written answer gives each message whole once it is logged, never as it is written; a spoken
    one gives its words as they are written, for a voice to speak them at once. A voice channel usually receives a
    message long before it is played: an interruption that comes after it was logged is recorded as an `AnswerCut`, so
    the history keeps only what the user heard.

    A written message takes over from the written answers to the messages before it in its session, once it is taken
    (steering), and so does the person stopping them (`interrupt`): an answer taken over stops at once, its messages
    already given stay, the one being written is abandoned, never given (`AnswerAbandoned`), a tool call running goes
    to its end, and no other round of the model starts, nor an action the home recognised. The next answer reads all
    of it in the conversation.

    The answer to a message signals (`Signal`), where its surface shows the signal (`Surface.signals`): heard as soon
    as it starts; done for a quick action done without a word, by the home or by the model; failed when no model could
    answer, which the journal keeps with why (`AnswerFailed`). What is heard aside (`InboundMessage.aside`) is not
    signalled heard: it may not be said to the assistant.

    Every answer to a message is written ahead: it starts the model with the message after the conversation, while
    the home system's own assistant tries to recognise an action. Recognised by the home, the model stops, and the
    action is done instead. A provisional answer (`provisional`) is to a message that may not be complete: what the
    model writes waits, and so does every effect (signals, tool calls, the conversation's events), until `confirm`: it
    is heard then, and goes on as any answer. `drop` leaves nothing but what the model's calls cost. An ordinary answer
    is a provisional one confirmed from the start.

    The answer to a notification is a draft, logged with its notification by whoever delivers it (`Agent.delivered`):
    it signals nothing, and fails its delivery when the model fails.

    What was said to the assistant for certain is answered to its end: words the person adds before hearing any of it
    complete it, or follow it once it acted (`continued`), and what was not said to the assistant leaves it alone. An
    action asked for goes to its end even when the answer is cut.

    Spoken, a sentence written beside tool calls is only for someone who waits: it is said once the tools take longer
    than `tool_quiet_s`, and never otherwise. Actions that need no word (`Tool.acknowledged`) are shown done where the
    surface shows it, as the home's are, and the model says nothing of them."""

    def __init__(
        self,
        agent: Agent,
        address: Address,
        medium: Medium,
        opening: InboundMessage | Notification,
        *,
        person: Person | None = None,
        turn: Turn | None = None,
        before: str = "",
        certain: bool = False,
        vouched: bool = False,
        provisional: bool = False,
    ) -> None:
        """`person`: whom a notification is for (who sent a message is found when the turn starts); `turn`: the turn
        a message goes on with, the person not having been done when it was answered (`continued`), and `before`, the
        words they said in it so far. `certain`: part of what it answers was said to the assistant for certain, so it
        never keeps silent; `vouched`: so was the message itself, though heard aside."""
        self._agent, self._address, self._person, self._medium = agent, address, person, medium
        # a message's surface is the device it came from, if its channel has several there
        self._surface = agent.surfaces(address, medium, opening.device if isinstance(opening, InboundMessage) else None)
        # what Nestor tells by itself on a device anyone at home may use is told to whoever is there
        self._speaker = Speaker.account(person.id) if person and not self._surface.shared else Speaker.unknown()
        self._opening = opening
        self._streams = medium is Medium.SPOKEN  # its words go out as they are written: a voice speaks them at once
        self.session = address.session if isinstance(opening, InboundMessage) else None  # a draft's is nobody's turn
        self._final = ""  # what the model wrote in its last round, once it asked for no more tools
        self._mentions: tuple[Mentioned, ...] = ()  # what the person's message names, once it is read
        self._voiced = False  # the answer goes back as voice messages (`_by_voice`), once the turn starts
        self._chunks: asyncio.Queue[str | Answer | Signal | Working | None] = asyncio.Queue()
        self._message: list[str] = []  # the message being written
        self._ended: list[tuple[str, AssistantTurn | None]] = []  # the messages written, logged if recorded
        self._made: list[FileRef] = []  # files the tools made, to go with the last message
        self._read = False  # someone reads it
        self._interrupted = False  # stopped from outside at once: interrupted aloud, dropped or continued
        self._followed = False  # the next message's reply took its place: nobody reads it, what it does goes on
        self._superseded = False  # a newer message took over, or the person stopped it: no round of the model starts
        self._over = False
        self._shown_heard = False  # begun: thinking, and shown heard
        self._turn: Turn | None = turn  # the turn this reply writes in, once a message opened it
        self._turn_id = turn.exchange.turn_id if turn else new_id()  # its id, known before it opens
        self._conversation: str | None = None  # the conversation it answers in, until its turn opens
        self._drafted_in: str | None = None  # the conversation a notification's draft belongs to
        self._said: _Said | None = None  # the person's message, once read
        self._before: asyncio.Task[tuple[Message, ...]] | None = None  # the conversation the answer is written from
        self._language: Locale | None = None  # the conversation's, with the person's words, once read
        self._writing: asyncio.Future[UserTurn] | None = None  # its opening words on their way to the journal
        self._passed: Passed | None = None  # why the home left the words to the model, written with the turn
        self._acted = False  # it called tools: what they did stands
        self._before_words = before
        self._words = ""  # the person's words in its turn, once read
        self.confirmed = not provisional
        # what is heard aside may not be said to it, and a notification may need no answer: any round may open
        # with `SILENT`, so its first words wait (`_waiting`) until they show it does not; what follows is the reason
        self._may_keep_silent = isinstance(opening, InboundMessage) and opening.aside and not certain
        self._said_to_it = vouched  # what was heard aside, found said to the assistant (`Addressed.YES`)
        self._holds = {_Hold.ADDRESSED} if self._may_keep_silent and agent.addressed is not None else set[_Hold]()
        self._pending: list[str] = []  # what it wrote while held back
        self._recognised: asyncio.Future[bool] = asyncio.get_running_loop().create_future()  # by the home, an action
        self._change = asyncio.Event()  # set, then replaced, whenever its confirmation or what holds it back changes
        # only a message said to it shows it was heard: a draft is read once written, and what is heard aside may
        # not be answered at all
        self._heard = isinstance(opening, InboundMessage) and not self._may_keep_silent
        self._waiting: str | None = ""
        self._silence: str | None = None
        self._streaming: asyncio.Task[None] | None = None  # what reads the model's words, while it writes
        # its message taken (written, or known never to be): the next message of its session is taken after it
        self._accepted: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._after = agent.replies.came(self) if self.session is not None else None  # the reply taken before it
        self._worker = asyncio.create_task(self._produce(), name=f"reply {address}")
        self._worker.add_done_callback(lambda _: self._gone())

    async def __aiter__(self) -> AsyncIterator[str | Answer | Signal | Working]:
        if self._read:
            raise ContractError("a reply can only be read once")
        self._read = True
        read = False
        try:
            while (chunk := await self._chunks.get()) is not None:
                yield chunk
            read = True
        finally:
            # whoever read it went away (its channel stopped, Nestor restarts): the answer stops too
            if not read and not self._followed:
                await self.close()
        if not (self._interrupted or self._followed):
            await self._worker  # surface a bug in the agent instead of ending silently

    async def close(self) -> None:
        self._interrupted = True
        self._worker.cancel()
        await asyncio.wait({self._worker})  # cancelled itself: a caller's own cancellation goes on
        self._end_turn()

    def _gone(self) -> None:
        """Its work is over, however it ended (even cancelled before it began): the next message of its session is
        taken, and whoever reads it hears the end."""
        if not self._accepted.done():
            self._accepted.set_result(None)
        self._tell_recognised(False)
        self._agent.replies.set(self, None)
        self._chunks.put_nowait(None)

    async def recognised(self) -> bool:
        return await asyncio.shield(self._recognised)

    def _tell_recognised(self, recognised: bool) -> None:
        if not self._recognised.done():
            self._recognised.set_result(recognised)

    async def _on_confirm(self) -> None:
        self._begun()
        self._write()
        self._changed()

    async def _on_drop(self) -> None:
        await self._cancel()
        if self._before is not None:  # never written: what it would have been written from is not needed either
            self._before.cancel()

    async def interrupt(self, heard: str) -> None:
        if not self.confirmed:  # nothing of it came out: nothing was heard
            await self.drop()
            return
        if not self._streams:  # given whole: what was given stands, nothing of the rest was seen
            self._supersede()
            return
        if self._interrupted:
            return
        await self._cancel()
        if self._writing is not None:  # its turn, open once they are written
            await self._written()
        *parts, rest = _share(heard, [text for text, _ in self._ended])
        if self._turn is not None:
            for (text, answer), part in zip(self._ended, parts, strict=True):
                if answer is not None and _letters(part) < _letters(text):
                    await self._turn.cut(answer, part)
            if "".join(self._message).strip() or not self._ended:
                await self._turn.answered(rest, interrupted=True)
        self._message.clear()
        self._end_turn()

    async def continued(self, message: InboundMessage) -> Reply | None:
        agent, opening = self._agent, self._opening
        assert isinstance(opening, InboundMessage)  # nobody answers a draft
        certain, vouched = not self._may_keep_silent or self._said_to_it, False
        if certain and agent.addressed is not None:  # not said to it, the words added must not touch the answer
            conversation = self._turn.exchange.conversation_id if self._turn else self._conversation
            last = await agent.conversations.last_answered(self._address, conversation)
            with attributed(purpose=CallPurpose.ADDRESSED, channel=self._address.channel, session=self.session):
                found = await agent.addressed.addressed(message.text, last)
            if found is Addressed.NO:
                await agent.overheard(message)
                return None
            vouched = found is Addressed.YES
        if self._acted or self._interrupted:  # what it did stands: the message is answered after it, in its own turn
            await self._followed_by_another()
            return AgentReply(agent, self._address, self._medium, message, certain=vouched, vouched=vouched)
        await self._cancel()
        if self._writing is not None:  # whether cut or not, they are written: what follows goes on in their turn
            await self._written()
        self._message.clear()
        if self._turn is None:  # nothing in the journal yet: one message said in two goes
            whole = replace(message, text=f"{opening.text.strip()} {message.text.strip()}".strip(),
                            attachments=(*opening.attachments, *message.attachments))  # fmt: skip
            return AgentReply(agent, self._address, self._medium, whole, certain=certain, vouched=vouched)
        await self._unheard(self._turn)
        return AgentReply(
            agent, self._address, self._medium, message, turn=self._turn, before=self._words, certain=certain,
            vouched=vouched,
        )  # fmt: skip

    async def _followed_by_another(self) -> None:
        """What it does goes to its end, and the next answer reads it in the conversation; nothing more of it is
        written nor given."""
        self._followed = True
        self._supersede()
        self._chunks.put_nowait(None)
        if self._turn is not None:
            await self._unheard(self._turn)

    async def _unheard(self, turn: Turn) -> None:
        """Nothing of what it wrote in `turn` was heard."""
        ended, self._ended = self._ended, []
        for _, answer in ended:
            if answer is not None:
                await turn.cut(answer, "")

    async def _cancel(self) -> None:
        """Stop it at once, from outside: it waits for nothing more and nothing more comes out of it. An action asked
        for goes to its end."""
        self._interrupted = True
        if not self._worker.done():
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
        self._chunks.put_nowait(None)

    def _supersede(self) -> None:
        """A newer message took over, or the person stopped the answer: the model stops at once, the message
        it was writing is abandoned; a tool call running goes to its end, its result kept for the next answer; no
        round of the model starts any more."""
        self._superseded = True
        if self._streaming is not None:
            self._streaming.cancel()

    async def _produce(self) -> None:
        agent = self._agent
        self._begun()
        opening = self._opening
        try:
            if isinstance(opening, InboundMessage):
                if not await self._accept(opening):
                    return
                async with agent.conversations.free(self._address):  # after the turn in progress, if any
                    await self._reply_to(opening)
            else:  # a notification's draft belongs to the conversation open there, if any
                conversation = await agent.conversations.current(self._address, self._medium)
                self._drafted_in = conversation or new_id()  # none open: what it finds holds for the draft alone
                self._conversation = conversation
                self._voiced = await self._by_voice(conversation)
                self._attribute()
                await self._answer(conversation)
                await self._end_message()
            self._end_turn()
        except asyncio.CancelledError:  # stopped from outside: it ends there
            raise
        except Exception:  # nothing comes out before the message is known complete, not even a failure
            await self._until(lambda: self.confirmed)
            raise

    def _begun(self) -> None:
        """Once the message is known complete, while the answer is produced: it is thinking, and shows it heard,
        once."""
        if self.confirmed and not self._worker.done() and not self._shown_heard:
            self._shown_heard = True
            self._agent.replies.set(self, ReplyPhase.THINKING)
            self._signal(Signal.HEARD)

    async def _by_voice(self, conversation: str | None) -> bool:
        """Whether the answer goes back as voice messages: the person's latest words here were one (the message
        answered, or what they said last in `conversation` for what Nestor brings by itself meanwhile, a task's result
        or a question), on a channel that sends them, with a voice to record it."""
        agent = self._agent
        if AttachmentKind.VOICE not in self._surface.sends or not agent.attachments.speaks:
            return False
        opening = self._opening
        if isinstance(opening, InboundMessage):
            said: InboundMessage | UserTurn | None = opening
        elif self._person is None:  # for no one in particular: nobody's way of speaking to follow
            return False
        else:  # theirs only: others may speak in the same conversation
            said = await agent.conversations.last_said(self._address, conversation, self._person.id)
        return said is not None and any(a.kind is AttachmentKind.VOICE for a in said.attachments)

    def _context(self) -> ToolContext:
        """The answer as its tools see it: where, who asked, the turn it belongs to, what it continues."""
        opening = self._opening
        return ToolContext(
            address=self._address,
            speaker=self._speaker,
            exchange=self._turn.exchange if self._turn else None,
            drafted_in=self._drafted_in,
            thread=opening.thread if isinstance(opening, Notification) else None,
            asked=not isinstance(opening, Notification),  # a person's message, not what Nestor brought by itself
            message=opening.id if isinstance(opening, InboundMessage) else None,
            shared=self._surface.shared,
            aside=isinstance(opening, InboundMessage) and opening.aside and not self._said_to_it,
            sees=self._agent.models.of(self._medium).vision,
            device=opening.device if isinstance(opening, InboundMessage) else None,
        )

    def _attribute(self) -> None:
        """Say what the answer's calls to models are for, in the task that makes them, from what it knows of itself so
        far: a person's message or Nestor's own telling, who it is for, where, and the conversation and turn (the one
        it answers in until its turn opens, and the turn's id, known before). It holds for the rest of the task."""
        opening, exchange = self._opening, self._turn.exchange if self._turn else None
        told = opening if isinstance(opening, Notification) else None
        attribute(
            purpose=CallPurpose.NOTIFICATION if told else CallPurpose.TURN,
            person=self._person.id if self._person else None,
            channel=self._address.channel,
            medium=self._medium,
            session=self._address.session,
            conversation=exchange.conversation_id if exchange else self._conversation,
            turn=exchange.turn_id if exchange else None if told else self._turn_id,
            origin=told.about.key if told else None,
        )

    async def _accept(self, message: InboundMessage) -> bool:
        """Take the person's message, once the one before it in its session was taken: read it (who said it, its
        files kept, what it names, its language), then write it once it is known complete, which opens its turn
        (`_open_turn`). `False`: it was taken already, under its id: nothing to answer."""
        agent = self._agent
        if self._after is not None:
            await asyncio.shield(self._after._accepted)
            self._after = None
        conversation = self._conversation = await agent.conversations.current(self._address, self._medium)
        self._voiced = await self._by_voice(conversation)
        self._speaker = await agent.speakers.of(message, conversation)
        self._person = agent.household.person(self._speaker.person) if self._speaker.person else None
        self._attribute()  # who spoke, before their voice message is transcribed
        kept = await agent.attachments.keep(message.attachments, self._context())
        heard = (a.transcript for a in kept if a.kind is AttachmentKind.VOICE and a.transcript)
        words = "\n".join(part for part in (message.text.strip(), *heard) if part)
        self._mentions = agent.mentions.named(words, self._person)
        self._language = await agent.conversations.language(self._address, self._medium, said=(words, message.language))
        self._words = " ".join(part for part in (self._before_words, words) if part)
        self._said = _Said(words, kept)
        self._write()  # once the message is known complete: now, or when it is
        if self._writing is None:  # provisional: taken once confirmed
            return True
        try:
            await asyncio.shield(self._writing)
        except ContractError:  # its id is logged already: the same message, sent again
            logger.info("a message taken already in %s: not answered again", self._address)
            return False
        return True

    def _write(self) -> None:
        """Start writing the person's message, once it is read and known complete: it opens the turn."""
        if self._said is not None and self.confirmed and self._writing is None:
            self._writing = asyncio.ensure_future(self._open_turn(self._said))

    async def _open_turn(self, said: _Said) -> UserTurn:
        """Write the person's message, and keep who said it. Written, it takes over from the answers to the messages
        before it in its session, when it is written itself: they stop short (steering)."""
        message = self._opening
        assert isinstance(message, InboundMessage)  # only a person's message is written so
        try:
            if self._turn is None:
                self._turn = await self._agent.conversations.turn(self._address, self._medium, turn_id=self._turn_id)
            written = await self._turn.said(
                said.words,
                self._medium,
                self._speaker,
                said.files,
                self._mentions,
                message.language,
                message.id,
                replies_to=message.replies_to,
            )
            if not self._streams:  # a voice in the same room goes on: it is cut by being spoken over
                for earlier in self._agent.replies.before(self):
                    if not earlier._streams:
                        earlier._supersede()
        finally:
            if not self._accepted.done():
                self._accepted.set_result(None)
        self._agent.speakers.remember(message, written)
        return written

    async def _reply_to(self, message: InboundMessage) -> None:
        """Answer the person's message, now that the turns before it are over: from the conversation as the journal
        has it, without the message (written meanwhile, or once known complete), which comes last."""
        assert self._said is not None and self._language is not None  # read when it was taken
        conversation = self._turn.exchange.conversation_id if self._turn else self._conversation
        self._before = asyncio.create_task(self._history(conversation, then=self._said.files, besides=message.id))
        await self._if_addressed(self._ahead(conversation, self._language), conversation)
        await self._end_message()

    async def _if_addressed(self, answering: Coroutine[None, None, None], conversation: str | None) -> None:
        """Answer, unless what was heard aside was not said to the assistant (`AddressedCheck`): the check runs while
        the answer is written, which waits for it. Not said to it, nothing comes out; the turn is kept, withheld.
        Said to it for sure, the satellite vouches for what it asks, as for a wake word."""
        check = self._agent.addressed if _Hold.ADDRESSED in self._holds else None
        if check is None:
            await answering
            return
        async with asyncio.TaskGroup() as group:
            answer = group.create_task(answering)
            last = await self._agent.conversations.last_answered(self._address, conversation)
            with attributed(purpose=CallPurpose.ADDRESSED):
                found = await check.addressed(self._words, last)
            self._said_to_it = found is Addressed.YES  # as with a wake word: what it asks is done there at once
            if found is Addressed.NO:
                self._discard(answer)
            else:
                self._release(_Hold.ADDRESSED)
        if found is Addressed.NO:
            await (await self._written()).withheld(checked=True)

    def _discard(self, answering: asyncio.Task[None]) -> None:
        """Stop the answer held back, and forget what it wrote: none of it comes out."""
        answering.cancel()
        self._message.clear()
        self._pending.clear()

    async def _written(self) -> Turn:
        """Its turn, open in the journal with the person's message once it is known complete, then why the home left
        the words to the model, if it did."""
        await self._until(lambda: self.confirmed)
        assert self._writing is not None  # read and complete: on its way
        await asyncio.shield(self._writing)
        assert self._turn is not None
        if self._passed is not None:
            passed, self._passed = self._passed, None
            await self._turn.passed_by_home(passed)
        self._attribute()  # in which turn
        return self._turn

    async def _history(
        self, conversation: str | None, *, then: Sequence[Attached] = (), besides: str | None = None
    ) -> tuple[Message, ...]:
        """`conversation` as the journal has it now, as the model reads it, without the message `besides`, before a
        message with the files `then`."""
        agent, model = self._agent, self._agent.models.of(self._medium)
        return await agent.conversations.history(
            self._address,
            conversation,
            max_events=agent.settings.history_events,
            names=agent.speakers.name_of,
            look=agent.attachments.shown,
            sees=model.vision,
            reads=model.reads,
            document_pages=model.document_pages,
            then=then,
            besides=besides,
        )

    def _local(self) -> LocalCommands | None:
        """The home system's own assistant, when it is asked first: only for words that may be an action, only where
        the surface shows it was done (`Signal.DONE`), never for what may not be said to the assistant."""
        commands = self._agent.commands
        if commands is None or self._may_keep_silent or not self._words or Signal.DONE not in self._surface.signals:
            return None
        return commands

    async def _ahead(self, conversation: str | None, language: Locale) -> None:
        """The answer, written from the conversation as it was with the message after it, while the home system's own
        assistant tries to recognise an action, in the conversation's `language`, which stops the model. Nothing comes
        out until the message is known complete and the home has told."""
        commands = self._local()
        if commands is None:
            self._tell_recognised(False)
            await self._answer(conversation, said=self._said)
            return
        self._holds.add(_Hold.HOME)
        async with asyncio.TaskGroup() as group:
            answering = group.create_task(self._answer(conversation, said=self._said))
            found = await commands.recognise(self._words, language_of(language))
            self._tell_recognised(isinstance(found, Recognised))
            if isinstance(found, Passed):  # the model's: what it writes comes out once confirmed
                self._passed = found
                self._release(_Hold.HOME)
            else:  # the home's: the model is not needed
                self._discard(answering)
        if isinstance(found, Passed):
            return
        await self._until(lambda: self.confirmed)
        if self._superseded:  # taken over before the home did it: nothing is done
            self._release(_Hold.HOME)
            await self._abandon(begun=False)
            return
        done = await self._act(commands, found)
        self._release(_Hold.HOME)
        if not done:
            await self._answer((await self._written()).exchange.conversation_id)

    async def _act(self, commands: LocalCommands, found: Recognised) -> bool:
        """Whether the home did what it recognised, the message known complete, its turn written meanwhile.
        Done, nothing is said and the surface shows it. Tried and failed, the model answers, the attempt in its
        history; what it left goes on to the model too."""
        self._acted = True  # whatever it may do stands

        async def act() -> LocalAnswer | Passed:
            local, turn = await asyncio.gather(commands.act(found), self._written())
            await (turn.passed_by_home(local) if isinstance(local, Passed) else turn.at_home(local))
            return local

        # done and written even when the answer is cut meanwhile
        local = await asyncio.shield(self._agent.to_its_end(act(), name=f"home {self._address}"))
        if isinstance(local, Passed) or local.outcome is Handled.FAILED:
            return False
        self._signal(Signal.DONE)
        return True

    async def _answer(self, conversation: str | None, *, said: _Said | None = None) -> None:
        """Answer in `conversation` as the journal has it, or, for the person's message `said`, as the journal has it
        without the message (`_before`), the message last."""
        agent = self._agent
        model = agent.models.of(self._medium)
        opening = self._opening
        unprompted = isinstance(opening, Notification)
        # what opens the turn and is not read from the journal: as it will be once written
        new = opening.text if isinstance(opening, Notification) else self._words if said else ""

        async def instructed() -> Instructions:
            looked_up = await agent.said(self._address, conversation, new, besides=self._turn_id if said else None)
            return await agent.instructions(
                self._address,
                self._surface,
                self._speaker,
                looked_up,
                unprompted=unprompted,
                told=self._person if unprompted else None,
                mentions=self._mentions,
                language=self._language,
            )

        history, instructions, reactions = await asyncio.gather(
            asyncio.shield(self._before) if said and self._before else self._history(conversation),
            instructed(),
            self._reactions(),
        )
        earlier = list(history)
        if isinstance(opening, Notification):
            shown = await self._look(seen_attached(opening.seen), model, earlier)
            history = (*earlier, notification_message(opening, shown, model.vision))
        elif said:
            shown = await self._look(said.files, model, earlier)
            message = user_message(
                said.words,
                said.files,
                self._speaker,
                names=agent.speakers.name_of,
                shown=shown,
                sees=model.vision,
                replies_to=opening.replies_to if isinstance(opening, InboundMessage) else None,
            )
            history = (*earlier, message)
        rules = [instructions.turn]
        if self._may_keep_silent:
            rules.append(OVERHEARD)
        if isinstance(opening, Notification):
            if opening.must_tell:
                rules.append(MUST_TELL)
            if opening.files:
                rules.append(FILES_GO.format(names=", ".join(f.name for f in opening.files)))
            if opening.thread and (told := await self._told(opening.thread)):
                rules.append(ALREADY_TOLD.format(told=told))
        if reactions:
            rules.append(REACTED.format(reactions="\n".join(self._reaction(r) for r in reactions)))
        if self._voiced:
            rules.append(VOICE_ANSWER)
        messages = [
            Message(role=Role.SYSTEM, layers=(instructions.stable, instructions.household), content="\n\n".join(rules)),
            *history,
        ]
        wait_s = agent.settings.tool_wait_s(self._medium)
        for done_rounds in range(agent.settings.max_tool_rounds):
            try:
                text, calls = await self._round(messages)
            except ProviderError as error:
                if isinstance(opening, Notification):  # a draft fails its delivery rather than excuse itself
                    raise
                await self._until_released()
                await self._failed(error)
                return
            except _Superseded:
                await self._abandon(begun=bool(done_rounds or self._message))
                return
            await self._until_released()
            if self._silence is not None and not calls:  # the round opened with `SILENT`: nothing more is said
                if self._may_keep_silent and not self._ended and self._turn is not None:  # heard aside, kept silent on
                    await self._turn.withheld(self._silence)
                self._final = text.strip()
                return
            context = self._context()
            ending = agent.toolbox.ends_turn(calls, context)
            written, waited, aside = text, self._waited(), ""
            if calls and not ending and self._spoken:
                aside = waited
            elif waited:
                self._say(waited)
            await self._end_message(last=not calls or ending)
            if not calls:
                self._final = text.strip()
                return
            if not ending:
                agent.replies.set(self, ReplyPhase.THINKING)
            self._acted = True
            for call in calls:
                self._working(call, context)
            running = asyncio.ensure_future(self._use(calls, context, wait_s))
            try:
                said_aside = bool(aside) and await self._kept_waiting(running, aside)
                done = await running
            finally:
                running.cancel()  # the turn stops waiting for them (`Toolbox.call`)
            if ending and all(d.ok for d in done):  # what it wrote with the calls was its last message
                self._final = text.strip()
                return
            if aside and not said_aside:
                text = ""  # never said: the model must not believe it was
            # words that may tell something (a question, more than a sentence, what an earlier round read) are not lost
            # with the sign: the model goes on
            tells = bool(written.strip()) and (bool(done_rounds) or asks(written) or past_a_sentence(written))
            if self._shows_done() and not tells and all(d.acknowledged for d in done):
                self._chunks.put_nowait(Signal.DONE)
                return
            messages.append(Message(role=Role.ASSISTANT, content=text, tool_calls=calls))
            self._made += [file for called in done for file in called.files]
            shown = await self._look(seen_attached([f for called in done for f in called.seen]), model, messages)
            messages += [
                tool_message(c.id, d.output, d.seen, shown, model.vision) for c, d in zip(calls, done, strict=True)
            ]

    async def _abandon(self, *, begun: bool) -> None:
        """A newer message took over, or the person stopped it: what was being written is dropped, never given, and
        the answer stops short, which the journal keeps once it had begun (words written, or a round done)."""
        await self._until_released()
        self._message.clear()
        if begun and self._turn is not None:
            await self._turn.abandoned()

    async def _reactions(self) -> list[Reaction]:
        """What people reacted with since the latest turn, where reactions show (`Channel.reacts`)."""
        if not self._surface.reacts:
            return []
        return await self._agent.conversations.reactions(self._address, besides=self._turn_id)

    def _reaction(self, reaction: Reaction) -> str:
        """A person's reaction as the model is told it: who, the emoji, and to which message."""
        who = self._agent.household.name_of(reaction.person, "someone")
        whose = "your message" if reaction.mine else "their message"
        what = f' "{shorten(reaction.text, QUOTE_CHARS)}"' if reaction.text else ""
        return f"- {who}: {reaction.emoji} to {whose}{what}"

    async def _look(self, files: Sequence[Attached], model: LanguageModel, request: list[Message]) -> Shown:
        """The files the model looks at now (none it cannot see or read). They come first: the oldest pictures of the
        `request` give way, so that it stays within what providers take."""
        wanted = to_show(files, model.vision, model.reads, model.document_pages)
        shown = await self._agent.attachments.shown(wanted) if wanted else {}
        _make_room(request, list(shown.values()))
        return shown

    async def _told(self, thread: str) -> str:
        """What the person was told in `thread` before, dated in the household's time, each answer cut short."""
        zone = ZoneInfo(self._agent.persona.timezone)
        return "\n".join(
            f"- {a.at.astimezone(zone):%A %d %B %H:%M}: {shorten(a.text, TOLD_CHARS)}"
            for a in await self._agent.conversations.told(thread)
        )

    async def _round(self, messages: list[Message]) -> tuple[str, tuple[ToolCall, ...]]:
        """One model call: its text said as it comes, its tool calls collected. Raises `_Superseded` when a newer
        message took over, before (the model is not asked) or while it writes (its calls are dropped)."""
        if self._superseded:
            raise _Superseded
        agent = self._agent
        opening = self._opening
        quiet = isinstance(opening, Notification) and not opening.acts  # only told: nothing to call
        request = ModelRequest(messages=tuple(messages), tools=() if quiet else agent.toolbox.specs(self._context()))
        text: list[str] = []
        calls: list[ToolCall] = []
        model = agent.models.of(self._medium)
        self._attribute()
        with attributed(prompt=_shape(request)):  # what the ledger shows of the request
            stream = model.stream(request)

            async def read() -> None:
                async for output in stream:
                    if isinstance(output, TextDelta) and output.text:
                        text.append(output.text)
                        self._pass(output.text)
                    elif isinstance(output, ToolCallRequested):
                        calls.append(output.call)  # the calls asked for are the signal, whatever reason it ends with

            self._streaming = asyncio.create_task(read(), name=f"model {self._address}")
            try:
                await self._streaming
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if not self._superseded or (current is not None and current.cancelling()):
                    raise  # stopped from outside, not taken over
                raise _Superseded from None
            finally:
                self._streaming = None
                await stream.aclose()
        return "".join(text), tuple(calls)

    def _pass(self, chunk: str) -> None:
        """Say `chunk`, unless the answer may still be `SILENT`: its first words wait until they show it is not.
        Spoken, its first sentence waits too: what follows it, or the round's end, says whether it came beside tool
        calls. A synthesis waits for the same to speak a sentence."""
        if self._waiting is None:
            self._say(chunk)
            return
        self._waiting += chunk
        start = self._waiting.lstrip()
        if start[: len(SILENT)].upper() == SILENT:  # kept silent: the rest is why
            self._silence = start[len(SILENT) :].strip()
        elif not SILENT.startswith(start.upper()) and (not self._spoken or past_a_sentence(start)):
            words, self._waiting = self._waiting, None
            self._say(words)

    @property
    def _spoken(self) -> bool:
        """Whether someone hears the answer as it comes."""
        return self._streams and isinstance(self._opening, InboundMessage)

    def _shows_done(self) -> bool:
        """Whether an action the model did may be shown done, without a word: where the surface shows it."""
        return self._spoken and Signal.DONE in self._surface.signals

    def _waited(self) -> str:
        """A round ended without keeping silent: its words still waiting to be said. The next round's first words wait
        too: a round that opens with `SILENT` says nothing more, whatever was said before it."""
        waiting, self._waiting, self._silence = self._waiting or "", "", None
        return "" if waiting.lstrip()[: len(SILENT)].upper() == SILENT else waiting

    async def _use(self, calls: Sequence[ToolCall], context: ToolContext, wait_s: float) -> list[Called]:
        """Run `calls` together, but for one that records who is speaking: it runs first, and the others, as the rest
        of the answer, know them."""
        toolbox, done = self._agent.toolbox, dict[int, Called]()
        for i, call in enumerate(calls):
            if toolbox.tells_speaker(call, context):
                done[i] = await toolbox.call(call, context, wait_s=wait_s)
        if done and self._turn is not None:
            speakers, exchange = self._agent.speakers, self._turn.exchange
            self._speaker = speakers.declared(self._address, exchange) or self._speaker
            self._person = self._agent.household.person(self._speaker.person) if self._speaker.person else None
            context = self._context()
        left = [i for i in range(len(calls)) if i not in done]
        others = await asyncio.gather(*(toolbox.call(calls[i], context, wait_s=wait_s) for i in left))
        done |= zip(left, others, strict=True)
        return [done[i] for i in range(len(calls))]

    async def _kept_waiting(self, running: asyncio.Future[list[Called]], aside: str) -> bool:
        """Whether the tools `running` keep the person waiting: `aside`, written beside their calls, is then said."""
        done, _ = await asyncio.wait((running,), timeout=self._agent.settings.tool_quiet_s)
        if done or self._superseded:
            return False
        self._say(aside)
        await self._end_message(last=False)
        return True

    async def _failed(self, error: ProviderError) -> None:
        """No model could answer (nor any of its fallbacks): what was written so far stays as said, the surface shows
        the failure (not for what was heard aside: it may not have been said to the assistant), and the journal keeps
        why."""
        await self._end_message()
        self._signal(Signal.FAILED)
        if self._turn is not None:
            await self._turn.failed(str(error))

    def _signal(self, signal: Signal) -> None:
        """Show `signal` on the surface, when it shows it (`Surface.signals`): only for a message said to the assistant
        (`_heard`). Never before it is known complete: heard is shown then (`_begun`), what fails or is done only
        happens after (`_until_released`)."""
        if self._heard and signal in self._surface.signals:
            self._chunks.put_nowait(signal)

    def _working(self, call: ToolCall, context: ToolContext) -> None:
        """Show the surface which tool it begins to use, and the public site it reads, as its signals: only for a
        message said to it."""
        if self._heard:
            self._chunks.put_nowait(Working(call.name, self._agent.toolbox.site(call, context)))

    def _say(self, text: str) -> None:
        """Add `text` to the message being written: given whole once it ends (`_end_message`), and as it comes when
        spoken, unless something holds it back."""
        self._message.append(text)
        if not self._streams:
            return
        if self._held():
            self._pending.append(text)
        else:
            self._out(text)

    def _out(self, text: str) -> None:
        self._chunks.put_nowait(text)
        if not isinstance(self._opening, Notification):  # a draft is only words to send later: still thinking
            self._agent.replies.set(self, ReplyPhase.SPEAKING)

    def _held(self) -> bool:
        """Whether something holds the answer back: a message that may not be complete, or a `_Hold`."""
        return not self.confirmed or bool(self._holds)

    def _release(self, hold: _Hold) -> None:
        """`hold` no longer holds the answer back."""
        self._holds.discard(hold)
        self._changed()

    def _changed(self) -> None:
        """Its confirmation or what holds it back changed: once nothing holds it, what it wrote comes out (and the rest
        as it comes); whatever waits on it looks again (`_until`)."""
        if not self._held():
            pending, self._pending = self._pending, []
            for text in pending:
                self._out(text)
        self._change.set()
        self._change = asyncio.Event()

    async def _until(self, ready: Callable[[], bool]) -> None:
        """Wait until `ready`, which only its confirmation or what holds it back can change."""
        while not ready():
            await self._change.wait()

    async def _until_released(self) -> None:
        """Wait until nothing holds the answer back: from then on, what it does is the conversation's."""
        await self._until(lambda: not self._held())
        if isinstance(self._opening, InboundMessage):
            await self._written()

    async def _end_message(self, *, last: bool = True) -> None:
        """The message being written is complete: log it with its files (nothing if it is empty), then hand it over
        whole. `last`: the turn ends with it (no tool call follows)."""
        text, self._message = "".join(self._message).strip(), []
        if not self._streams and self._turn is not None:  # a written message is whole: a closing marker never goes
            text, _ = silenced(text)
        if not text:
            return
        # a draft (no turn) takes its files and its recording along once delivered (`Agent.compose`)
        attaching = self._turn is not None and (self._voiced or (last and bool(self._made)))
        files = await self._files(text, last=last) if attaching else Outgoing()
        answer = await self._turn.answered(text, attachments=files.kept) if self._turn else None
        self._ended.append((text, answer))
        self._chunks.put_nowait(Answer(text, files.sent, last=last))
        if not self._streams and not isinstance(self._opening, Notification):  # said, whole
            self._agent.replies.set(self, ReplyPhase.SPEAKING)

    async def _files(self, text: str, *, last: bool) -> Outgoing:
        """What goes with a message: its recording, when the answer goes back in voice, and on the last one the files
        the tools made that the channel can send."""
        made, self._made = (self._made, []) if last else ([], self._made)
        return await self._agent.attachments.outgoing(text, made, self._surface.sends, voiced=self._voiced)

    def _end_turn(self) -> None:
        """The reply is over, written or cut: the conversation's silence starts now (nothing when it never was)."""
        if not self._over and self._turn is not None and self.confirmed:
            self._turn.end()
        self._over = True


def _share(heard: str, messages: list[str]) -> list[str]:
    """What was heard of each message, then of the one being written: the heard words go to each
    message in turn, by length without spaces, since the synthesis may cut words differently."""
    words, parts = heard.split(), []
    for text in messages:
        room, taken = _letters(text), []
        while words and len(words[0]) <= room:
            room -= len(words[0])
            taken.append(words.pop(0))
        parts.append(" ".join(taken))
    return [*parts, " ".join(words)]


def _letters(text: str) -> int:
    return len("".join(text.split()))


def _shape(request: ModelRequest) -> PromptShape:
    """What `request` is made of: its instructions, by layer (the first message: `stable` and `household` before what
    the turn brings), and its tools."""
    instructions = request.messages[0]
    stable, household = instructions.layers
    return PromptShape(
        stable=len(stable),
        household=len(household),
        turn=len(instructions.content),
        tools=len(request.tools),
        tool_chars=sum(
            len(t.name) + len(t.description) + len(json.dumps(t.parameters, ensure_ascii=False)) for t in request.tools
        ),
    )


def _make_room(request: list[Message], new: Sequence[Image | Document]) -> None:
    """Drop the oldest pictures of `request`, in place, until it shows no more than `IMAGES` images and `SHOWN_BYTES`
    with `new` (their notes stay: the model knows they were there)."""

    def over() -> bool:
        files = [*(f for m in request for f in (*m.images, *m.documents)), *new]
        return sum(isinstance(f, Image) for f in files) > IMAGES or sum(len(f.data) for f in files) > SHOWN_BYTES

    for position, message in enumerate(request):
        while message.images and over():
            message = request[position] = replace(message, images=message.images[1:])
