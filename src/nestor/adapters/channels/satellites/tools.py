"""The tools linked devices offer the model (`device.tools`): a robot's gestures, a sensor of its own.

A device is a place: its tools are offered in its room's conversation only (the toolbox keeps them to the channel's
turns: `Channel.tool_providers`), to whoever speaks there, named
`device_<name>` with the risk the device declares. A call goes over the device's current link and waits for its
result `TOOL_WAIT_S` at most; the toolbox journals it like any call. When two devices of one room declare the same
name, the one the person speaks through runs it, else the one whose id comes first, whichever linked first, so a
reconnection does not move it.
"""

from collections.abc import Mapping, Sequence

from nestor.adapters.channels.satellites.link import SatelliteLink
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, Tool, ToolContext, ToolFailed, ToolProvider
from nestor.modules.satellites import TOOLS, DeviceTool
from nestor.modules.satellites.wire import TOOL_WAIT_S

PREFIX = "device_"  # what a device's tool is named by, for the model


class DeviceTools(ToolProvider):
    """The tools of the devices `links` holds, linked to the channel that offers them."""

    name = "device-tools"

    def __init__(self, links: Mapping[str, SatelliteLink]) -> None:
        self._links = links

    def tools(self) -> Sequence[Tool]:
        return ()

    def tools_for(self, context: ToolContext) -> Sequence[Tool]:
        """Each tool its room's devices declare, once, run by the first of them."""
        offered: dict[str, Tool] = {}
        for device, link in sorted(self._links.items(), key=lambda linked: (linked[0] != context.device, linked[0])):
            if link.satellite.room != context.address.conversation or TOOLS not in link.allowed:
                continue
            for declared in link.manifest.tools:
                if (name := PREFIX + declared.name) not in offered:
                    offered[name] = _tool(name, device, declared, self._links)
        return tuple(offered.values())


def _tool(name: str, device_id: str, declared: DeviceTool, links: Mapping[str, SatelliteLink]) -> Tool:
    runs_it = links[device_id].satellite
    called = runs_it.name or runs_it.model  # as the turn's surface names it

    async def run(arguments: Mapping[str, object], _context: ToolContext) -> str:
        link = links.get(device_id)  # its current link: it may have reconnected since it was offered
        if link is None:
            raise ToolFailed(f"{device_id} is not connected")
        return await link.call_tool(declared.name, dict(arguments))

    spec = ToolSpec(name, declared.described(called), dict(declared.parameters))
    return Tool(spec=spec, run=run, risk=Risk(declared.risk.value), timeout_s=TOOL_WAIT_S)
