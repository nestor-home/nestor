"""What the central agent sees of messaging: a tool to write or speak to someone of the household, and the
questions still waiting for an answer, on both sides."""

from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType

from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, Tool, ToolContext, ToolFailed, ToolProvider
from nestor.modules.conversation import (
    ContextProvider,
    Layer,
    Mentioned,
    MentionKind,
    MentionSource,
    Sections,
    TurnContext,
)
from nestor.modules.household import Household, Person
from nestor.modules.initiative.messaging.book import MessageBook

HOW_TO_MESSAGE = (
    'To tell someone of the household something, now or for someone else ("ask her what she wants for '
    'dinner", "send me the news on Telegram"), call message_person: it reaches them where they are (aloud in '
    "their room, or in writing), unless a channel or writing is asked for. Set expects_reply for a question: their "
    "answer comes back to you, and you pass it on with message_person to whoever asked, with answers set to the "
    "question's id, in their own words: quote what they said, tone included, rather than tidying it up. Confirm "
    "briefly once it is sent; you will hear if it could not get through."
)


class MessageTools(ToolProvider, ContextProvider, MentionSource):
    """`channels`: the kind of each channel by its name (`Bot Mathis` is a `telegram`), so that a channel can be asked
    for either way."""

    name = "message-tools"

    def __init__(self, book: MessageBook, household: Household, *, channels: Mapping[str, str]) -> None:
        self.book, self.household, self.channels = book, household, MappingProxyType(dict(channels))

    def tools(self) -> Sequence[Tool]:
        people = [p.id for p in self.household.people]
        send = {
            "type": "object",
            "properties": {
                "person": {"type": "string", "enum": people, "description": "who to tell"},
                "text": {"type": "string", "description": "what to tell them, as you would tell it to them"},
                "expects_reply": {"type": "boolean", "description": "a question whose answer you will pass on"},
                "in_writing": {"type": "boolean", "description": "write it rather than say it"},
                "channel": {
                    "type": "string",
                    "description": "the channel asked for, by its name or its kind (telegram)",
                },
                "answers": {"type": "string", "description": "the id of the question this message answers"},
            },
            "required": ["person", "text"],
        }
        return (
            Tool(
                spec=ToolSpec("message_person", "Tell someone of the household something, now.", send),
                run=self._send,
                risk=Risk.WRITE,
            ),
        )

    def guidance(self) -> str:
        names = ", ".join(f"{p.name} ({p.id})" for p in self.household.people)
        return f"{HOW_TO_MESSAGE}\nThe people you can reach: {names}."

    async def context(self, turn: TurnContext) -> Sections:
        """The questions waiting on both sides: messages someone received are theirs, given only to them."""
        if (person := turn.person) is None or not turn.speaker.private:
            return {}
        lines = []
        for q in self.book.open_questions():
            asker = self.household.person(q.requested_by).name if q.requested_by else "you"
            if q.to == person.id:
                lines.append(f"- [{q.message_id}] {asker} asked {person.name}: {q.text}")
            elif q.requested_by == person.id:
                lines.append(f"- [{q.message_id}] asked {self.household.person(q.to).name}: {q.text} (no answer yet)")
        return {Layer.TURN: "Questions waiting for an answer:\n" + "\n".join(lines)} if lines else {}

    async def _send(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        """Anyone at home may have a message passed on ("tell Léa dinner is ready"), signed by the room they spoke
        in; a question needs to know whom its answer goes back to. A message to the person this answer already
        reaches, the same way, is not sent twice."""
        sender = self.household.person(context.person) if context.person else None
        to = self._person(str(arguments["person"]))
        if sender is not None and not sender.may_write_to(to.id):
            raise ToolFailed(f"{sender.name} may not have you write to {to.name}")
        if sender is None and arguments.get("expects_reply") is True:
            raise ToolFailed("ask who is asking first: the answer must go back to someone")
        channel = self._channel(to, str(arguments["channel"])) if arguments.get("channel") else None
        answers = str(arguments["answers"]) if arguments.get("answers") else None
        if answers and not any(q.message_id == answers for q in self.book.open_questions()):
            raise ToolFailed(f"no open question {answers}")
        if _answer_reaches(to, context, channel):
            return {"status": f"not sent: this answer already reaches {to.name} here, write it in your answer"}
        message = await self.book.request(
            to.id,
            str(arguments["text"]),
            requested_by=sender.id if sender else None,
            origin=context.address,
            in_writing=arguments.get("in_writing") is True,
            channel=channel,
            expects_reply=arguments.get("expects_reply") is True,
            answers=answers,
            exchange=context.exchange,
        )
        return {"message_id": message.message_id, "status": "sending"}

    def _channel(self, to: Person, wanted: str) -> str:
        """The channel asked for among those `to` has an account on, by its name or, when it is the only one of its
        kind there, by its kind."""
        theirs = sorted({a.channel for a in to.accounts})
        if not theirs:
            raise ToolFailed(f"{to.name} has no account on any channel: leave channel out")
        wanted = wanted.strip().casefold()
        named = [c for c in theirs if c.casefold() == wanted] or [
            c for c in theirs if self.channels.get(c, "").casefold() == wanted
        ]
        if len(named) == 1:
            return named[0]
        listed = ", ".join(f"{c} ({self.channels[c]})" if c in self.channels else c for c in theirs)
        if named:
            raise ToolFailed(f"{to.name} has several {wanted} accounts: name one of {listed}")
        raise ToolFailed(f"{to.name} has no account on {wanted}; their channels: {listed}")

    def _person(self, wanted: str) -> Person:
        found = next(
            (p for p in self.household.people if wanted.casefold() in (p.id.casefold(), p.name.casefold())), None
        )
        if found is None:
            raise ToolFailed(f"no one called {wanted} in the household")
        return found

    def mentionable(self, person: Person | None) -> Iterable[Mentioned]:
        for someone in self.household.people:
            yield Mentioned(
                kind=MentionKind.PERSON, id=someone.id, handle=someone.id, label=someone.name, aliases=(someone.name,)
            )

    def instruction(self, mentioned: Mentioned) -> str:
        return (
            f"{mentioned.label} (person {mentioned.id}), of the household; what is for them goes through message_person"
        )


def _answer_reaches(to: Person, context: ToolContext, channel: str | None) -> bool:
    """Whether the answer being written already goes where the message would: it is for `to`, written in their own
    conversation (their account there, or where they are reached), whoever opened the turn, and the message asks for no
    other channel. A group conversation is not theirs: what is private goes to them alone."""
    here = context.address
    theirs = here in (to.address_on(here.channel), to.reach)
    return context.person == to.id and theirs and channel in (None, here.channel)
