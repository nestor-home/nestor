"""The agent's persona and the instructions built from it for each turn."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from nestor.core import duration
from nestor.core.i18n import Locale
from nestor.modules.channels import Medium, Surface
from nestor.modules.conversation.types import SILENT, Elsewhere, Situation
from nestor.modules.household import Person
from nestor.modules.identity import Identified

SPOKEN = """Everything you write is spoken aloud. Answer briefly: one or two sentences unless asked to explain.
Start with a very short sentence (three to six words): the voice only starts once it is complete.
Never use Markdown, lists, URLs or emoji."""

WRITTEN = """You are writing in a chat. Be concise and natural; light formatting only when it helps."""

ENGLISH = Locale("en")

HONESTY = """Never claim something was done without its result. If you cannot do something, say so plainly."""

NOTIFICATIONS = f"""Some messages are notifications, marked [Notification, …]: what comes back to you by itself, a \
task's result, an alert that rang, a message to pass on. Answer one as a message of yours to the person it is for, \
unprompted: briefly, in your own words, never with internal identifiers. Do what it asks with your tools first: only \
your last message reaches them, so never announce what you are about to do. If there is nothing they need to know (a \
check that found nothing, a result that changes nothing for them), answer {SILENT} followed by the reason in a few \
words, and nothing else: nothing is sent, the reason is kept. Write {SILENT} exactly so, in English, whatever language \
you write in."""

MUST_TELL = f"""What opens this turn must reach them, whatever they asked to hear about: tell them, in a message of \
yours. {SILENT} is not an answer here."""

OVERHEARD = f"""This satellite keeps listening after your answer, so you may hear people in the room talking to each \
other. When what you hear is not said to you, answer {SILENT} followed by the reason in a few words, and nothing else: \
nothing is said. Write {SILENT} exactly so, in English."""

FILES_GO = """These files go with your answer, sent with it: {names}. Mention them as attached, never as something \
to fetch elsewhere."""

ALREADY_TOLD = """You already wrote to them about this; what you told them, oldest first:
{told}
Tell only what is new or has changed since (another offer, a lower price, something that ended): what they already \
know is not news."""

STEERED = """Their new message interrupted your answer to the previous one: what you wrote of it was seen, and what \
your tools did stands. Answer with both in mind, without starting over."""

REACTED = """Reactions since your last turn, as on a messaging app: they ask for no answer of their own; keep them in \
mind when they matter.
{reactions}"""

VOICE_ANSWER = """Your answer goes back as a voice message: write it to be heard, briefly, without Markdown, lists, \
URLs or emoji."""


@dataclass(frozen=True, slots=True)
class Instructions:
    """The instructions of a turn, from the most stable to the most variable: what never changes
    (who the agent is, its rules, how to use each module), what changes now and then (the household),
    and this turn's (the time, who speaks, what is going on)."""

    stable: str
    household: str
    turn: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Persona:
    """Who the agent is. `character` is free text written by the distribution (Richie's personality); `version`, the
    version of Nestor it runs on."""

    name: str
    character: str
    languages: tuple[Locale, ...] = (ENGLISH,)  # BCP 47, what the household speaks, the most spoken first
    timezone: str = "UTC"
    version: str | None = None

    @property
    def locale(self) -> Locale:
        """The household's language: the first it speaks."""
        return self.languages[0]

    def instructions(
        self,
        *,
        situation: Situation,
        now: datetime,
        guidance: tuple[str, ...] = (),
        people: tuple[Person, ...] = (),
        household: tuple[str, ...] = (),
        turn: tuple[str, ...] = (),
    ) -> Instructions:
        local = now.astimezone(ZoneInfo(self.timezone))
        names = ", ".join(p.name for p in people)
        surface = situation.surface
        return Instructions(
            stable=_joined(
                f"Your name is {self.name}: you are the assistant of this household.",
                f"You run on Nestor {self.version}." if self.version else "",
                self.character.strip(),
                f"The household speaks {', '.join(self.languages)}. Answer in the language the person speaks or writes "
                f"to you, {self.locale} unless they use another one; what you say before using a tool too.",
                SPOKEN if surface.medium is Medium.SPOKEN else WRITTEN,
                surface.style.strip(),
                HONESTY,
                NOTIFICATIONS,
                *guidance,
            ),
            household=_joined(f"The household: {names}." if names else "", *household),
            turn=_joined(
                f"Now: {local:%A %d %B %Y, %H:%M} ({self.timezone}).",
                _where(surface),
                _speaking(situation),
                _spoken_in(situation),
                situation.home or "",
                _elsewhere(situation.elsewhere, now),
                *turn,
            ),
        )


def _where(surface: Surface) -> str:
    """Through what the assistant speaks now, what it can do there and how it stands."""
    how = "speaking aloud" if surface.medium is Medium.SPOKEN else "writing"
    lines = [f"Where you are: {how} through {_place(surface)}."]
    if surface.shared:
        lines.append("Anyone at home may use it: it tells the place, never who speaks.")
    if surface.abilities:
        lines.append(f"It can {', '.join(surface.abilities)}.")
    if surface.tools:
        lines.append(f"Tools of the devices there: {', '.join(surface.tools)}.")
    if surface.state:
        lines.append(f"It is {', '.join(surface.state)}.")
    return " ".join(lines)


def _speaking(situation: Situation) -> str:
    """Who speaks, and how anyone knows: the agent asks when it matters and nobody is known."""
    person, by, told = situation.person, situation.speaker.by, situation.told
    if situation.unprompted:
        hears = "; anyone there hears it" if situation.surface.shared else ""
        whom = told.name if told else "no one in particular"
        return f"Who is speaking: nobody; you speak by yourself, for {whom}{hears}."
    if person is not None and by is Identified.VOICE:
        return f"Who is speaking: {person.name}, recognised by their voice."
    if person is not None and by is Identified.SAID:
        return f"Who is speaking: {person.name}, who said so; nothing confirms it."
    if person is not None:
        return f"Who is speaking: {person.name}."
    if situation.surface.shared:
        return "Who is speaking: someone at home; you do not know who."
    return "Who is speaking: you do not know who."


def _spoken_in(situation: Situation) -> str:
    """The language a spoken conversation is in: speech recognition may hear a few words as another one."""
    language = situation.language
    if language is None:
        return ""
    return (
        f"This conversation is spoken in {language}: answer in {language}, even when a few words were heard as "
        "another language."
    )


def _elsewhere(others: tuple[Elsewhere, ...], now: datetime) -> str:
    """The assistant's other conversations still open: one entity, in several places at once."""
    if not others:
        return ""
    lines = [f"- {_place(o.surface)}: with {', '.join(o.people) or 'nobody'}, {_ago(now - o.last)}" for o in others]
    return "Your other conversations still open (each its own: never mix them up with this one):\n" + "\n".join(lines)


def _place(surface: Surface) -> str:
    return f"{surface.name} in the room {surface.room}" if surface.room else surface.name


def _ago(elapsed: timedelta) -> str:
    seconds = elapsed.total_seconds()
    return "just now" if seconds < 60 else f"{duration(seconds)} ago"


def _joined(*parts: str) -> str:
    return "\n\n".join(part for part in parts if part)
