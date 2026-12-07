"""What the central agent sees of do not disturb: tools to start and end one, and the ones that last."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, Tool, ToolContext, ToolFailed, ToolProvider
from nestor.modules.conversation import ContextProvider, Layer, Sections, TurnContext
from nestor.modules.initiative.delivery.disturb import DoNotDisturb, DoNotDisturbBook

HOW_TO_QUIET = (
    'When someone asks you to be quiet for a while ("silence for 3 hours", "don\'t disturb us until 9 pm"), call '
    "do_not_disturb: by default the room they speak in; the whole home when their words say so. Until then you say "
    "nothing unprompted there, but people may still wake a satellite and talk to you. To speak again before, "
    "end_do_not_disturb."
)


class DoNotDisturbTools(ToolProvider, ContextProvider):
    """`rooms` gives the rooms that have a satellite, by their names; times are in `timezone`."""

    name = "do-not-disturb-tools"

    def __init__(self, book: DoNotDisturbBook, *, rooms: Callable[[], frozenset[str]], timezone: str) -> None:
        self.book, self._rooms, self._zone = book, rooms, ZoneInfo(timezone)

    def tools(self) -> Sequence[Tool]:
        start = {
            "type": "object",
            "properties": {
                "until": {"type": "string", "description": "the local date and time it ends: 2026-11-03T21:00"},
                "rooms": {
                    "type": "array",
                    "items": {"type": "string", "enum": sorted(self._rooms())},
                    "description": "where; the room you are spoken to in when left out",
                },
                "home": {"type": "boolean", "description": "the whole home (default false)"},
            },
            "required": ["until"],
        }
        end = {
            "type": "object",
            "properties": {"do_not_disturb_id": {"type": "string"}},
            "required": ["do_not_disturb_id"],
        }
        return (
            Tool(
                spec=ToolSpec(
                    "do_not_disturb", "Say nothing unprompted in rooms, or the whole home, until a time.", start
                ),
                run=self._start,
                risk=Risk.WRITE,
            ),
            Tool(
                spec=ToolSpec("end_do_not_disturb", "Speak up again where you were asked to be quiet.", end),
                run=self._end,
                risk=Risk.WRITE,
            ),
        )

    def guidance(self) -> str:
        return HOW_TO_QUIET

    async def context(self, turn: TurnContext) -> Sections:
        if not self.book.active:
            return {}
        listed = "\n".join(
            f"- [{d.id}] {self._where(d)} until {self._local(d.until)}" for d in self.book.active.values()
        )
        return {Layer.HOUSEHOLD: f"Do not disturb:\n{listed}"}

    async def _start(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        try:
            until = datetime.fromisoformat(str(arguments["until"]))
        except ValueError as error:
            raise ToolFailed(f"cannot read the time: {error}") from None
        until = until.replace(tzinfo=self._zone) if until.tzinfo is None else until
        if until <= self.book.clock():
            raise ToolFailed(f"{self._local(until)} has already passed")
        known = self._rooms()
        rooms: frozenset[str] = frozenset()
        if arguments.get("home") is not True:
            named = arguments.get("rooms")
            if named is not None and not isinstance(named, list):
                raise ToolFailed("rooms is a list")
            rooms = frozenset(str(r) for r in named or ())
            if not rooms and context.address.conversation in known:
                rooms = frozenset({context.address.conversation})
            if not rooms:
                raise ToolFailed("say which rooms, or the whole home")
            if unknown := sorted(rooms - known):
                raise ToolFailed(f"no satellite in {', '.join(unknown)}: rooms are {', '.join(sorted(known))}")
        quiet = await self.book.begin(rooms, until, by=context.person)
        return {"do_not_disturb_id": quiet.id, "where": self._where(quiet), "until": self._local(until)}

    async def _end(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        quiet_id = str(arguments["do_not_disturb_id"])
        if not await self.book.end(quiet_id, by=context.person):
            raise ToolFailed(f"no do not disturb {quiet_id!r}")
        return {"ended": quiet_id}

    def _where(self, quiet: DoNotDisturb) -> str:
        return ", ".join(sorted(quiet.rooms)) if quiet.rooms else "the whole home"

    def _local(self, moment: datetime) -> str:
        return f"{moment.astimezone(self._zone):%Y-%m-%d %H:%M}"
