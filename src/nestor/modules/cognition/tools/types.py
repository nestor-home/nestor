"""A tool: its description for the model, its risk, and the code that runs it."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from nestor.core import NestorError, PersonId
from nestor.modules.channels import Address, Attachment, Exchange
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.identity import Identified, Speaker

type ToolOutput = str | Mapping[str, object] | list[object]


@dataclass(frozen=True, slots=True)
class Made:
    """What a tool returns with files: `output` goes to the model, `files` (a picture it drew) go with the answer,
    where the channel can send them, and `seen` (a picture it took) go to the model, which looks at them, when it sees
    images."""

    output: ToolOutput
    files: tuple[Attachment, ...] = ()
    seen: tuple[Attachment, ...] = ()


class Risk(StrEnum):  # how much a call may do, each level more than the one before: ordered
    READ = "read"  # observes only
    WRITE = "write"  # changes something that can be undone (a light, a note)
    # unlocks, disarms, opens the garage, sends for someone: done at once when asked on a shared device of the home,
    # confirmed by the person first on their own account or in a turn nobody opened (an alert)
    SENSITIVE = "sensitive"
    RESTRICTED = "restricted"  # never from a shared device of the home; elsewhere, sensitive

    @property
    def level(self) -> int:
        return _LEVELS.index(self)

    def __lt__(self, other: object) -> bool:
        return self.level < other.level if isinstance(other, Risk) else NotImplemented

    def __le__(self, other: object) -> bool:
        return self.level <= other.level if isinstance(other, Risk) else NotImplemented

    def __gt__(self, other: object) -> bool:
        return self.level > other.level if isinstance(other, Risk) else NotImplemented

    def __ge__(self, other: object) -> bool:
        return self.level >= other.level if isinstance(other, Risk) else NotImplemented

    @property
    def guarded(self) -> bool:
        """Whether a call of this risk may not run at once: sensitive, or more."""
        return self >= Risk.SENSITIVE


_LEVELS = tuple(Risk)


_NOBODY = Speaker.unknown()


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolContext:
    """Who asked, and in which conversation: `exchange` is the turn the call belongs to, for the events the tool
    writes; `drafted_in`, the conversation a notification is drafted in, which has no turn until it is delivered: the
    one open there, or the draft's own. `speaker` says how sure anyone is of who asked; `thread`, what a notification
    that opened the turn continues, for what the tool starts that comes back later; `shared`, whether it is said
    through a device anyone at home may use, which vouches for the place, so for what is asked there, never for what
    it only overheard (`aside`); `sees`, whether the model answering looks at pictures (only then is a tool that
    `looks` offered); `device`, the one that heard it (`InboundMessage.device`)."""

    address: Address
    speaker: Speaker = _NOBODY
    exchange: Exchange | None = None
    drafted_in: str | None = None
    thread: str | None = None  # what the turn continues, when a notification opened it (`Notification.thread`)
    asked: bool = False  # a person opened the turn, rather than Nestor: what the call starts is theirs to hear of
    message: str | None = None  # the id of the person's message the turn answers, when one opened it
    shared: bool = False  # the turn's surface is a device anyone at home may use (`Surface.shared`): a satellite
    aside: bool = False  # heard there without being said to the assistant for sure (`InboundMessage.aside`)
    sees: bool = False
    device: str | None = None

    @property
    def person(self) -> PersonId | None:
        return self.speaker.person

    @property
    def conversation(self) -> str | None:
        """The conversation the call belongs to: its turn's, or the one a notification is drafted in."""
        return self.exchange.conversation_id if self.exchange is not None else self.drafted_in

    @property
    def live(self) -> bool:
        """A conversation the person takes part in on their own account: what they write there is theirs."""
        return self.speaker.by is Identified.ACCOUNT and self.person is not None and self.exchange is not None


def ask_who(context: ToolContext) -> str:
    """What to do when a call needs to know who asks: on a shared device they can say it, and the call goes again."""
    if not context.shared:
        return "you do not know who is writing: say you cannot"
    return (
        "ask who is asking, record it with speaker_is, then call again; if they are not of the household, say "
        "you cannot"
    )


@dataclass(frozen=True, slots=True)
class SensitiveWhen:
    """The calls of a tool that are sensitive, or `risk` (restricted), for what they act on: one of the `arguments`'
    values appears in the call's argument of that name, ignoring case (`garage` in `device_class`, `lock` in `domain`,
    `porte` in a `name`). A rule written by the household for its own devices: a home server's tools cover lights and
    locks alike. `tool` `None`: every tool of the server that acts (a home's rule for its doors, whichever tool opens
    them)."""

    tool: str | None
    arguments: Mapping[str, tuple[str, ...]]
    risk: Risk = Risk.SENSITIVE

    def applies_to(self, tool: str, risk: Risk) -> bool:
        """Whether it judges this tool's calls: the tool it names, or any with `tool` `None`. A rule never makes a
        tool that only reads sensitive."""
        return risk is not Risk.READ and self.tool in (None, tool)

    def matches(self, arguments: Mapping[str, object]) -> bool:
        """Whether a call it applies to acts on what it names."""
        for name, values in self.arguments.items():
            given = arguments.get(name)
            found = given if isinstance(given, list | tuple) else [given] if given is not None else []
            if any(v.casefold() in str(g).casefold() for g in found for v in values):
                return True
        return False


def bounded(value: object, *, default: int, maximum: int) -> int:
    """A count a model gave as an argument, between 1 and `maximum`; `default` when it gave none or no number."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return default
    try:
        return max(1, min(int(value), maximum))
    except ValueError:
        return default


class ToolFailed(NestorError):
    """A tool could not do what was asked; the message is shown to the model, so it says why."""


# the `title` argument of a tool that creates something the household finds again in a list (a task, an
# alert): the model names it as it creates it, short enough for a card and for a question that quotes it
TITLE_CHARS = 80
TITLE: Mapping[str, object] = {
    "type": "string",
    "maxLength": TITLE_CHARS,
    "description": (
        "Short name a person would recognise it by in a list: 2 to 6 words, in the household's language, not a "
        "sentence, no final period, not the instruction repeated"
    ),
}


def title_of(text: object) -> str | None:
    """A title as the household's lists keep it, whoever gives it: on one line, not empty, at most `TITLE_CHARS`;
    `None` when `text` is not one."""
    title = " ".join(text.split()) if isinstance(text, str) else ""
    return title if 0 < len(title) <= TITLE_CHARS else None


def titled(arguments: Mapping[str, object]) -> str:
    """The `title` a model gave what it creates; the call fails without one."""
    title = title_of(arguments.get("title"))
    if title is None:
        raise ToolFailed("title must be a short name, a few words")
    return title


@dataclass(frozen=True, slots=True, kw_only=True)
class Tool:
    """`risk` is the tool's; `assess`, when given, decides it call by call from the arguments (turning a light off is
    a write, unlocking the door is sensitive). `owner` is the person whose own data it reads or acts on (their
    mailbox): it serves them only. `looks`: it brings pictures for the model to look at (`Made.seen`), so it is offered
    only to a model that sees images (`ToolContext.sees`). `account_vouches`: a sensitive call asked in a live
    conversation on the person's own account needs nothing more; one in a turn nobody opened is still confirmed in
    writing (handing work to an executor with real power). `connection`, the connected account it acts on, by its
    id. `site`, when given, names what a call reads that anyone may see, for a surface that shows the assistant at
    work (`Working.site`): the public site of a web page; nothing private, so a tool says it only of what is public.
    `ends_turn`: once the round's calls ran, the model is not asked again, unless one of them failed (it says so);
    what it wrote with the calls is its last message (closing a conversation: a goodbye, and nothing after it).
    `acknowledged`, when given, tells from what a call gave that all it was asked is done and nothing of it needs
    saying: where the surface shows a quick action done (`Signal.DONE`), a round of only such calls is shown done
    instead of told. `tells_speaker`: it records who is speaking, so it runs before the round's other calls, which
    know them (`ToolContext.speaker`)."""

    spec: ToolSpec
    run: Callable[[Mapping[str, object], ToolContext], Awaitable[ToolOutput | Made]]
    risk: Risk = Risk.READ
    assess: Callable[[Mapping[str, object]], Risk] | None = None
    owner: PersonId | None = None
    looks: bool = False
    account_vouches: bool = False
    connection: str | None = None
    site: Callable[[Mapping[str, object]], str | None] | None = None
    timeout_s: float = 60.0  # at most: past the turn's wait, it goes on in the background
    ends_turn: bool = False
    acknowledged: Callable[[ToolOutput], bool] | None = None
    tells_speaker: bool = False

    @property
    def name(self) -> str:
        return self.spec.name

    def risk_of(self, arguments: Mapping[str, object]) -> Risk:
        return self.assess(arguments) if self.assess is not None else self.risk

    def site_of(self, arguments: Mapping[str, object]) -> str | None:
        """The public site a call reads, as anyone may see it (`site`); `None` for a tool that says none."""
        return self.site(arguments) if self.site is not None else None

    @property
    def guarded(self) -> bool:
        """Whether the model is told a call may not run at once (it waits for the person's confirmation, or is refused
        on a shared device): not for a tool the person's account vouches for, whose calls run at once where they are
        asked, and whose refusals say why."""
        return (self.risk.guarded or self.assess is not None) and not self.account_vouches
