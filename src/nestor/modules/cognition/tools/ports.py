"""The tool provider port: a source of tools whose set may change while Nestor runs."""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from nestor.core import Component
from nestor.modules.cognition.model import ToolCall
from nestor.modules.cognition.tools.types import Tool, ToolContext, ToolOutput


class ToolProvider(Component, ABC):
    """Contract: `tools` and `tools_for` are cheap and reflect the current state (a connection enabled or revoked
    changes them); tool names are unique across providers, in each context.

    `on_demand`: its `tools` stay out of the model's requests until `find_tools` finds them, or the model calls one by
    its name, in a conversation; then they are offered for the rest of it. For a server of many tools that are rarely
    needed: each request would otherwise carry all their schemas. Its `name` is the group the model is told to look
    in."""

    on_demand: bool = False

    @abstractmethod
    def tools(self) -> Sequence[Tool]:
        """The tools offered in every conversation; a channel's own provider (`Channel.tool_providers`), in every
        conversation of that channel."""

    def tools_for(self, context: ToolContext) -> Sequence[Tool]:
        """The tools offered only where and to whom `context` says, besides `tools` (a device's own, in its room's
        conversation): none by default."""
        return ()


class InWriting(ABC):
    """The person's own written channel, which their account authenticates: what a shared device cannot settle
    goes there. A sensitive action on their own account asked aloud, or one asked in a turn nobody opened (an alert),
    waits there for their answer; what belongs to someone, asked by a voice nobody recognised, is written to them
    there."""

    @abstractmethod
    async def confirm(self, call: ToolCall, context: ToolContext, *, about: str) -> ToolOutput:
        """Have `context.person` confirm `call` (`about`: what the tool does): asked in the conversation when it is
        on their account (`ToolContext.live`), in writing on it otherwise. Once they approve, it runs where it was
        asked. Returns what the agent says meanwhile."""

    @abstractmethod
    async def send(self, call: ToolCall, output: str, context: ToolContext) -> ToolOutput:
        """Write what `call` found to `context.person`; returns what the agent tells the room meanwhile."""
