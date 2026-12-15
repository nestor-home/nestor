"""What the central agent sees of messaging: a tool to write or speak to someone of the household, one to send the
person who speaks something on one of their own channels, and where that person reads."""

from collections.abc import Iterable, Mapping, Sequence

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
from nestor.modules.household import Household, Person, Reach
from nestor.modules.initiative.messaging.book import MessageBook

HOW_TO_MESSAGE = (
    'To tell someone of the household something, now or for someone else ("ask her what she wants for '
    'dinner"), call message_person: it reaches them where they are (aloud in their room, or in writing), unless a '
    "channel or writing is asked for. What they say back about it, you pass on to whoever asked the same way, in their "
    "own words: quote what they said, tone included, rather than tidying it up. To send the person you talk with "
    'something on one of their own channels ("send me that on my phone"), call send_to. Confirm briefly once it is '
    "sent; you will hear if it could not get through."
)


class MessageTools(ToolProvider, ContextProvider, MentionSource):
    """`channels`: the kind of each channel by its name (`Bot Mathis` is a `telegram`), so that a channel can be asked
    for either way; `reach`: where each person reads in writing (their web thread among their channels)."""

    name = "message-tools"

    def __init__(
        self, book: MessageBook, household: Household, *, channels: Mapping[str, str], reach: Reach | None = None
    ) -> None:
        self.book, self.household, self.channels = book, household, dict(channels)
        self.reach = reach or Reach()

    def tools(self) -> Sequence[Tool]:
        people = [p.id for p in self.household.people]
        send = {
            "type": "object",
            "properties": {
                "person": {"type": "string", "enum": people, "description": "who to tell"},
                "text": {"type": "string", "description": "what to tell them, as you would tell it to them"},
                "in_writing": {"type": "boolean", "description": "write it rather than say it"},
                "channel": {
                    "type": "string",
                    "description": "the channel asked for, by its name or its kind (telegram)",
                },
            },
            "required": ["person", "text"],
        }
        to_self = {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "one of their channels where they read you, by its name or its kind (telegram)",
                },
                "text": {"type": "string", "description": "what to send them, written for them to read there"},
            },
            "required": ["channel", "text"],
        }
        return (
            Tool(
                spec=ToolSpec("message_person", "Tell someone of the household something, now.", send),
                run=self._send,
                risk=Risk.WRITE,
            ),
            Tool(
                spec=ToolSpec(
                    "send_to", "Send the person you talk with something now, on one of their channels.", to_self
                ),
                run=self._send_to,
                risk=Risk.WRITE,
            ),
        )

    def guidance(self) -> str:
        names = ", ".join(f"{p.name} ({p.id})" for p in self.household.people)
        return f"{HOW_TO_MESSAGE}\nThe people you can reach: {names}."

    async def context(self, turn: TurnContext) -> Sections:
        """Where the person who speaks reads you, by channel: what they may ask something sent to."""
        person = turn.person
        channels = self.reach.channels(person) if person else ()
        if person is None or not channels:
            return {}
        theirs = ", ".join(self._named(c) for c in channels)
        return {Layer.TURN: f"{person.name} reads you in writing on: {theirs}."}

    async def _send_to(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        """What the person who speaks asks to have on one of their own channels: written there, wherever they are."""
        if context.person is None:
            raise ToolFailed("you do not know who you are talking with: ask who it is first")
        return await self._send({**arguments, "person": context.person}, context)

    async def _send(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        """Anyone at home may have a message passed on ("tell Léa dinner is ready"), signed by the room they spoke
        in. A message to the person this answer already reaches, the same way, is not sent twice."""
        sender = self.household.person(context.person) if context.person else None
        to = self._person(str(arguments["person"]))
        if sender is not None and not sender.may_write_to(to.id):
            raise ToolFailed(f"{sender.name} may not have you write to {to.name}")
        channel = self._channel(to, str(arguments["channel"])) if arguments.get("channel") else None
        if self._answer_reaches(to, context, channel):
            return {"status": f"not sent: this answer already reaches {to.name} here, write it in your answer"}
        message = await self.book.request(
            to.id,
            str(arguments["text"]),
            requested_by=sender.id if sender else None,
            origin=context.address,
            in_writing=arguments.get("in_writing") is True,
            channel=channel,
            exchange=context.exchange,
        )
        return {"message_id": message.message_id, "status": "sending"}

    def _channel(self, to: Person, wanted: str) -> str:
        """The channel asked for among those `to` reads in writing, by its name or, when it is the only one of its kind
        there, by its kind."""
        theirs = self.reach.channels(to)
        if not theirs:
            raise ToolFailed(f"{to.name} reads you on no channel: leave channel out")
        wanted, key = wanted.strip(), wanted.strip().casefold()
        named = [c for c in theirs if c.casefold() == key] or [
            c for c in theirs if self.channels.get(c, "").casefold() == key
        ]
        if len(named) == 1:
            return named[0]
        listed = ", ".join(self._named(c) for c in theirs)
        if named:
            raise ToolFailed(f"{to.name} has several {wanted} accounts: name one of {listed}")
        raise ToolFailed(f"{to.name} does not read you on {wanted}; their channels: {listed}")

    def _answer_reaches(self, to: Person, context: ToolContext, channel: str | None) -> bool:
        """Whether the answer being written already goes where the message would: it is for `to`, written in their own
        conversation (one of the places they read you, or where they are reached), whoever opened the turn, and the
        message asks for no other channel. A group conversation is not theirs: what is private goes to them alone."""
        here = context.address
        theirs = here in (self.reach.on(to, here.channel), self.reach.written(to))
        return context.person == to.id and theirs and channel in (None, here.channel)

    def _named(self, channel: str) -> str:
        """A channel by its name, and its kind when it has another (`Bot Mathis (telegram)`)."""
        kind = self.channels.get(channel)
        return f"{channel} ({kind})" if kind and kind != channel else channel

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
