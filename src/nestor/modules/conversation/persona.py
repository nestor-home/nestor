"""The agent's persona and the instructions built from it for each turn."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from nestor.core.i18n import Locale, Message
from nestor.modules.channels import Medium, Surface
from nestor.modules.conversation.types import SILENT, Elsewhere, FallbackReason, Handled, Situation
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

VOICE_ANSWER = """Your answer goes back as a voice message: write it to be heard, briefly, without Markdown, lists, \
URLs or emoji."""

FALLBACKS: Mapping[FallbackReason, Message] = {
    FallbackReason.MODEL_UNAVAILABLE: Message.of("fallback-model-unavailable"),
    FallbackReason.MODEL_SLOW: Message.of("fallback-model-slow"),
    FallbackReason.RECOGNITION_UNAVAILABLE: Message.of("fallback-recognition-unavailable"),
    FallbackReason.SYNTHESIS_UNAVAILABLE: Message.of("fallback-synthesis-unavailable"),
}

# what is said of a request the home system's own assistant took and said nothing of (it answers with words)
HOME_SAID: Mapping[Handled, Message] = {
    Handled.ACTED: Message.of("home-done"),
    Handled.FAILED: Message.of("home-failed"),
}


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
    locale: Locale = ENGLISH  # BCP 47: the fixed phrases the assistant says (fallbacks…)
    language: str = "English"  # the household's, as the instructions name it: answered in by default
    timezone: str = "UTC"
    version: str | None = None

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
                f"Answer in the language the person speaks or writes to you, {self.language} unless they use another "
                "one; what you say before using a tool too.",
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
                _who(situation),
                _elsewhere(situation.elsewhere, now),
                *turn,
            ),
        )

    def fallback(self, reason: FallbackReason) -> Message:
        return FALLBACKS[reason]


def _where(surface: Surface) -> str:
    """Through what the assistant speaks now, what it can do there and how it stands."""
    how = "speaking aloud" if surface.medium is Medium.SPOKEN else "writing"
    lines = [f"Where you are: {how} through {_place(surface)}."]
    if surface.shared:
        lines.append("Anyone at home may use it: it tells the place, never who speaks.")
    if surface.abilities:
        lines.append(f"It can {', '.join(surface.abilities)}.")
    if surface.tools:
        lines.append(f"Its own tools: {', '.join(surface.tools)}.")
    if surface.state:
        lines.append(f"It is {', '.join(surface.state)}.")
    return " ".join(lines)


def _who(situation: Situation) -> str:
    """Who speaks, and how anyone knows (the agent asks when it matters and nobody is known); who is home."""
    return _joined(_speaking(situation), situation.home or "")


def _speaking(situation: Situation) -> str:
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


def _elsewhere(others: tuple[Elsewhere, ...], now: datetime) -> str:
    """The assistant's other conversations still open: one entity, in several places at once."""
    if not others:
        return ""
    lines = [f"- {_place(o.surface)}: with {', '.join(o.people) or 'nobody'}, {_ago(now - o.last)}" for o in others]
    return "Your other conversations still open (each its own: never mix them up with this one):\n" + "\n".join(lines)


def _place(surface: Surface) -> str:
    return f"{surface.name} in the room {surface.room}" if surface.room else surface.name


def _ago(elapsed: timedelta) -> str:
    minutes = int(elapsed.total_seconds() // 60)
    if minutes < 1:
        return "just now"
    return f"{minutes} min ago" if minutes < 60 else f"{minutes // 60} h ago"


def _joined(*parts: str) -> str:
    return "\n\n".join(part for part in parts if part)
