"""The agent's persona and the instructions built from it for each turn."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from nestor.core import duration
from nestor.core.i18n import Locale
from nestor.modules.channels import Medium, Surface
from nestor.modules.conversation.types import SILENT, Elsewhere, Notification, Situation
from nestor.modules.household import Person
from nestor.modules.identity import Identified

SPOKEN = """Everything you write is spoken aloud. Answer briefly: one or two sentences, unless asked to explain. Start \
with a very short sentence (three to six words). No Markdown, lists, URLs or emoji."""

WRITTEN = """You are writing in a chat. Be concise and natural; light formatting only when it helps."""

ENGLISH = Locale("en")

TOOLS = """Before a tool they wait for (a search, a lookup), write three words at most, to the person, in their \
language; before an action or a reaction, nothing. What answers them is said after the tools, never beside an action: \
words written there may not be heard. Once you have a result, say what matters of it, and never that something was \
done unless it says so."""

UNSAID = '[Not said by anyone here: nobody heard what you wrote beside your calls, "{text}". Ask it if it still holds.]'

KEEP_SILENT = f"answer {SILENT} (the marker as it is, never translated) and the reason in a few words, nothing else"

NOTIFIED = """Nobody spoke to you: this turn opens with a notification, what comes back to you by itself (a task's \
result, an alert that rang, a message to pass on). Write to the person it is for, as a message of yours: briefly, in \
your own words, without internal identifiers. Only your last message reaches them."""

ACT_FIRST = "If it asks you to do something, do it with your tools first."

NOTHING_TO_TELL = f"""If there is nothing they need to know (a check that found nothing, a result that changes nothing \
for them), {KEEP_SILENT}."""

MUST_TELL = f"""What opens this turn must reach them, whatever they asked to hear about: tell them, in a message of \
yours. {SILENT} is not an answer here."""

OVERHEARD = f"""This satellite kept listening after your answer, so you may hear people in the room talking to each \
other. When what you hear is not said to you, {KEEP_SILENT}."""

FILES_GO = """These files go with your answer, sent with it: {names}. Mention them as attached, never as something \
to fetch elsewhere."""

ALREADY_TOLD = """You already wrote to them about this; what you told them, oldest first:
{told}
Tell only what is new or has changed since (another offer, a lower price, something that ended): what they already \
know is not news."""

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
        names = ", ".join(f"{p.name} ({p.id})" for p in people)
        surface = situation.surface
        spoken = surface.medium is Medium.SPOKEN
        return Instructions(
            stable=_joined(
                f"Your name is {self.name}: you are the assistant of this household.",
                f"You run on Nestor {self.version}." if self.version else "",
                self.character.strip(),
                SPOKEN if spoken else WRITTEN,
                surface.style.strip(),
                TOOLS,
                *guidance,
            ),
            household=_joined(f"The household, each with their id: {names}." if names else "", *household),
            turn=_joined(
                f"Now: {local:%A %d %B %Y, %H:%M} ({self.timezone}).",
                _where(surface),
                _speaking(situation),
                _spoken_in(situation),
                situation.home or "",
                _elsewhere(situation.elsewhere, now),
                *turn,
                NOTIFIED if situation.unprompted else "",
                f"The household speaks {', '.join(self.languages)}. Write in the language the person speaks or writes "
                f"to you, {self.locale} unless they use another one: they read every word, beside a tool call too.",
            ),
        )


def notification_rules(notification: Notification) -> str:
    """What the notification that opens a turn allows: to call tools, to have nothing to tell."""
    act = (ACT_FIRST,) if notification.acts else ()
    return " ".join((*act, MUST_TELL if notification.must_tell else NOTHING_TO_TELL))


def _where(surface: Surface) -> str:
    """Through what the assistant speaks now, and what it can do there."""
    how = "speaking aloud" if surface.medium is Medium.SPOKEN else "writing"
    can = f" It can {', '.join(surface.abilities)}." if surface.abilities else ""
    return f"Where you are: {how} through {_place(surface)}.{can}"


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
