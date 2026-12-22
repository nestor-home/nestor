"""Closing a spoken conversation: once woken, a satellite listens until nothing is said to the assistant for a while,
or until the person is done. The model hears "thanks, that's all" or "be quiet" and closes it with `end_conversation`,
offered only where a conversation is open aloud."""

from collections.abc import Mapping, Sequence

from nestor.adapters.channels.satellites.voice.audio import SatelliteVoice
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, Tool, ToolContext, ToolProvider

END = ToolSpec(
    "end_conversation",
    "Close this spoken conversation: the satellite stops listening once your answer is played. Call it when the "
    'person is done with you ("thanks, that\'s all", "be quiet", "never mind"), and answer with a few words of '
    "goodbye or nothing.",
    {"type": "object", "properties": {}},
)


class ConversationClosing(ToolProvider):
    name = "satellite-conversations"

    def __init__(self, voice: SatelliteVoice) -> None:
        self._voice = voice

    def tools(self) -> Sequence[Tool]:
        return ()

    def tools_for(self, context: ToolContext) -> Sequence[Tool]:
        if not self._voice.listening(context.address):
            return ()
        return (Tool(spec=END, run=self._end, risk=Risk.WRITE, ends_turn=True),)

    async def _end(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        await self._voice.end(context.address)
        return {"closed": True}
