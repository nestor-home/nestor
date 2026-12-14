"""The tools linked devices offer the model (`device.tools`): a robot's gestures, a sensor of its own.

A device is a place: its tools are offered in its room's conversation only, to whoever speaks there, named
`device_<name>` with the risk the device declares. A call goes over the device's current link and waits for its
result `TOOL_WAIT_S` at most; the toolbox journals it like any call. When two devices of one room declare the same
name, the one whose id comes first runs it, whichever linked first, so a reconnection does not move it; a move is
logged.
"""

import logging
from collections.abc import Iterator, Mapping, Sequence

from nestor.adapters.channels.satellites.link import SatelliteLink
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, Tool, ToolContext, ToolFailed, ToolProvider
from nestor.modules.satellites import TOOLS, DeviceTool
from nestor.modules.satellites.wire import TOOL_WAIT_S

logger = logging.getLogger(__name__)

PREFIX = "device_"  # what a device's tool is named by, for the model


class DeviceTools(ToolProvider):
    """The tools of the devices `links` holds, linked to the channel `channel_id`."""

    name = "device-tools"

    def __init__(self, channel_id: str, links: Mapping[str, SatelliteLink]) -> None:
        self._channel_id, self._links = channel_id, links
        self._owners: dict[tuple[str, str], str] = {}  # (room, tool name) → the device that last ran it, to log moves

    def tools(self) -> Sequence[Tool]:
        return ()

    def tools_for(self, context: ToolContext) -> Sequence[Tool]:
        if context.address.channel != self._channel_id:
            return ()
        room = context.address.conversation
        offered: list[Tool] = []
        for name, device, declared in self._declared(room):
            offered.append(_tool(name, device, declared, self._links))
            if (before := self._owners.get((room, name))) != device:
                self._owners[room, name] = device
                if before is not None:
                    logger.info("satellites: %s of %s now runs on %s, not %s", name, room, device, before)
        return tuple(offered)

    def names(self, room: str) -> tuple[str, ...]:
        """The names of the tools offered in `room`'s conversation."""
        return tuple(name for name, _, _ in self._declared(room))

    def _declared(self, room: str) -> Iterator[tuple[str, str, DeviceTool]]:
        """Each tool offered in `room`, as the model names it, with the device that runs it and what it declared."""
        seen: set[str] = set()
        for device, link in sorted(self._links.items()):
            if link.satellite.room != room or TOOLS not in link.allowed:
                continue
            for declared in link.manifest.tools:
                if (name := PREFIX + declared.name) not in seen:
                    seen.add(name)
                    yield name, device, declared


def _tool(name: str, device_id: str, declared: DeviceTool, links: Mapping[str, SatelliteLink]) -> Tool:
    async def run(arguments: Mapping[str, object], _context: ToolContext) -> str:
        link = links.get(device_id)  # its current link: it may have reconnected since it was offered
        if link is None:
            raise ToolFailed(f"{device_id} is not connected")
        return await link.call_tool(declared.name, dict(arguments))

    spec = ToolSpec(name, declared.description, dict(declared.parameters))
    return Tool(spec=spec, run=run, risk=Risk(declared.risk.value), timeout_s=TOOL_WAIT_S)
