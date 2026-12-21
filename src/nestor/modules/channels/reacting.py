"""Reacting, as on a messaging app: on a channel whose people see reactions (`ChatChannel`), Nestor may answer a
message with an emoji under it, instead of words or along with them. The channel offers `react` in its own turns only
(`Channel.tool_providers`), and only in a turn a person's message opened: the reaction goes to that message."""

from collections.abc import Awaitable, Callable, Mapping, Sequence

from nestor.modules.channels.types import Address, is_emoji
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, Tool, ToolContext, ToolFailed, ToolProvider

REACT = ToolSpec(
    "react",
    "React to the person's message with one emoji, shown under it as on a messaging app. When a reaction says all "
    'there is to say (an acknowledgement, thanks, a simple "ok"), react and write nothing more: no message is sent. '
    "Otherwise write as usual, with a reaction or without. Never describe the reaction in words.",
    {
        "type": "object",
        "properties": {"emoji": {"type": "string", "description": "One emoji, such as 👍 ❤️ 😂 🙏"}},
        "required": ["emoji"],
    },
)

type React = Callable[[Address, str, str], Awaitable[None]]  # where, to which message, with what


class Reacting(ToolProvider):
    """`react`, which reacts by `react` to the person's message that opened the turn."""

    name = "reactions"

    def __init__(self, react: React) -> None:
        self._react = react

    def tools(self) -> Sequence[Tool]:
        return ()

    def tools_for(self, context: ToolContext) -> Sequence[Tool]:
        return (Tool(spec=REACT, run=self._run, risk=Risk.WRITE),) if context.message is not None else ()

    async def _run(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        emoji = str(arguments.get("emoji", "")).strip()
        if not is_emoji(emoji):
            raise ToolFailed(f"{emoji!r} is not one emoji")
        assert context.message is not None  # offered only then
        await self._react(context.address, context.message, emoji)
        return {"reacted": emoji}
