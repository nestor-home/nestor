"""What other modules contribute to the conversation."""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from nestor.core import PersonId
from nestor.modules.channels import Address
from nestor.modules.conversation.types import LocalAnswer, Mentioned, Passed, Recognised
from nestor.modules.household import Person
from nestor.modules.identity import Speaker


class Layer(StrEnum):
    """Where a section goes in the instructions, which run from the most stable to the most variable so that a
    provider's prompt cache keeps the most of them."""

    HOUSEHOLD = "household"  # changes now and then, the same for everyone: what is remembered, the alerts
    TURN = "turn"  # changes from a turn to the next, or depends on who speaks: the tasks running


type Sections = Mapping[Layer, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnContext:
    """What a turn is about, for the modules that add to its instructions."""

    person: Person | None  # who speaks, when known
    speaker: Speaker  # how it is known: give what belongs to them only when `speaker.private`
    address: Address
    said: str | None  # the person's last messages, or what the agent is asked to convey: what to look up
    mentions: tuple[Mentioned, ...] = ()  # what the person's message names with `@`


class ContextProvider(ABC):
    """Adds to the agent's instructions: how to use the module (`guidance`, the same on every turn) and what
    it knows now (`context`: running tasks, what is remembered…), each section in its layer, none when it has
    nothing to say. Must be fast: it runs before every answer."""

    def guidance(self) -> str | None:
        """How the agent uses this module: fixed for the instance's life, it opens the instructions."""
        return None

    @abstractmethod
    async def context(self, turn: TurnContext) -> Sections: ...

    async def anticipate(self, said: str) -> None:
        """A turn will look things up with `said` (`TurnContext.said`) before anyone knows who speaks: start what
        takes long, so that `context` finds it ready. Nothing by default."""
        return


class WhoIsHome(ABC):
    """Who of the household is home now, for the turn's situation: told on every turn the home system answers, to
    whoever speaks. Contract: cheap and never raises; `None` when nothing is known now."""

    @abstractmethod
    def told(self, to: PersonId | None) -> str | None:
        """Where each person is, as `to` may be told: their own place and that of whoever shares it, by each person's
        rule. `None`: someone the turn does not know for sure, who learns only who is home or away."""


class LocalCommands(ABC):
    """The home system's own assistant, for the usual actions it does without a language model, faster and in every
    language it speaks (Home Assistant's: its intents, its exposed devices, their aliases and areas). A request goes
    there first wherever the turn's surface can show an action done without a word (`Signal.DONE`), whether it was
    said or typed; what it does not understand, and every question, go on to the model, whose words they need.

    Recognising and acting are apart, so that a request can be recognised while it may not be complete (a provisional
    reply) and acted on only once it is.

    Contract: `recognise` never acts. It leaves to the model, as `Passed.GUARDED`, what the household's rules say needs
    the person's go-ahead, and what it cannot check first; as `Passed.QUESTION`, a request that would only be answered;
    as `Passed.UNREACHABLE`, the home system down or slow. `act` does what it recognised: `Passed.UNREACHABLE` when the
    home system could not be asked, before anything was asked to be done; once it was, `Handled.FAILED`, since part of
    it may have been done. Neither raises."""

    @abstractmethod
    async def recognise(self, text: str, language: str) -> Recognised | Passed:
        """What it would do of `text`, said in `language` (`fr`), doing nothing; or why it leaves it to the model."""

    @abstractmethod
    async def act(self, recognised: Recognised) -> LocalAnswer | Passed:
        """Do what it recognised."""


class MentionSource(ABC):
    """A module whose things a message can name with `@` (its people, rooms, executors, accounts), and what naming
    one asks of the agent. Contract: `mentionable` is cheap and never raises (it runs as people type); each handle it
    proposes is `[a-z0-9_-]+`; it offers only what `person` may use (`None`: someone at home, unknown)."""

    @abstractmethod
    def mentionable(self, person: Person | None) -> Iterable[Mentioned]: ...

    @abstractmethod
    def instruction(self, mentioned: Mentioned) -> str:
        """For the model, in English: what it is and what naming it asks for."""


class DocumentReader(ABC):
    """The text of a document someone sent (a PDF, a text file), for the model to read.

    Contract: `reads` says which media types it knows; `read` returns the text, empty when the document has none (a
    scanned page), and `None` when it cannot be read (damaged, encrypted). It never raises for a document's content."""

    @abstractmethod
    def reads(self, media_type: str) -> bool: ...

    @abstractmethod
    async def read(self, data: bytes, media_type: str) -> str | None: ...

    async def pages(self, data: bytes, media_type: str) -> int | None:
        """How many pages it has, for a reader that can tell (a PDF); `None` otherwise."""
        return None
