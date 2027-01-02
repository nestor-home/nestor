"""A device's own tools: offered in its room's conversation only, run on the device over its link, journaled."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import cast

import pytest
from fastapi import WebSocket

from nestor.adapters.channels.satellites import tools as device_tools
from nestor.adapters.channels.satellites.gateway import Connection
from nestor.adapters.channels.satellites.link import SatelliteLink
from nestor.adapters.channels.satellites.tools import DeviceTools
from nestor.core import Capability
from nestor.modules.channels import Address
from nestor.modules.cognition.model import ToolCall
from nestor.modules.cognition.tools import Risk, Toolbox, ToolCalled, ToolCompleted, ToolContext, ToolProvider
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    TOOLS,
    DeclaredCapability,
    DeviceTool,
    LinkEnd,
    Manifest,
    Satellite,
    ToolRisk,
    WakeWords,
    wire,
)
from nestor.testing.channels import InMemoryChannel
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

from .test_link import CUISINE, MANIFEST, Socket, settle

LOOK = DeviceTool(
    name="look_toward",
    description="Turn the robot's head toward a direction of the room.",
    parameters={"type": "object", "properties": {"direction": {"type": "string"}}, "required": ["direction"]},
    risk=ToolRisk.WRITE,
)
TEMPERATURE = DeviceTool(
    name="temperature", description="The temperature the device measures.", parameters={"type": "object"},
    risk=ToolRisk.READ,
)  # fmt: skip
TOOLED = replace(MANIFEST, capabilities=(DeclaredCapability(TOOLS),), tools=(LOOK, TEMPERATURE))
CHANNEL = "satellites"
KITCHEN = ToolContext(address=Address(CHANNEL, "cuisine"))
UP = {"direction": "up"}


class Devices(InMemoryChannel):
    """A channel whose own tools are those of its linked devices."""

    def __init__(self, links: dict[str, SatelliteLink]) -> None:
        super().__init__(CHANNEL)
        self.links = links

    def tool_providers(self) -> list[ToolProvider]:
        return [DeviceTools(self.links)]


class Home:
    """The devices linked to the satellites channel, and a toolbox offering their tools."""

    def __init__(self, journal: Journal) -> None:
        self.journal = journal
        self.links: dict[str, SatelliteLink] = {}
        self.toolbox = Toolbox(journal, channels=[Devices(self.links)])
        self._running: list[asyncio.Task[LinkEnd]] = []
        self.sockets: dict[str, Socket] = {}

    async def link(
        self,
        satellite: Satellite = CUISINE,
        manifest: Manifest = TOOLED,
        allowed: frozenset[Capability] = frozenset({TOOLS}),
    ) -> Socket:
        socket = self.sockets[satellite.id] = Socket()
        words = WakeWords(self.journal, MemoryBlobStore(), default="Richie")

        async def report(_status: object) -> None: ...

        link = SatelliteLink(Connection(cast(WebSocket, socket), allowed), satellite, manifest, self.journal,
                             wake_words=words, reported=report)  # fmt: skip
        self.links[satellite.id] = link

        async def typed(_link: SatelliteLink, _text: str) -> None: ...

        self._running.append(asyncio.create_task(link.run(typed)))
        await settle()
        return socket

    def offered(self, context: ToolContext = KITCHEN) -> list[str]:
        return [spec.name for spec in self.toolbox.specs(context)]


@asynccontextmanager
async def home() -> AsyncGenerator[Home]:
    house = Home(Journal(MemoryEventLog()))
    try:
        yield house
    finally:
        for socket in house.sockets.values():
            socket.leave()
        await asyncio.wait_for(asyncio.gather(*house._running), 5)


def calls(socket: Socket) -> list[wire.ToolCallIntent]:
    return [m for m in socket.messages() if isinstance(m, wire.ToolCallIntent)]


async def received(socket: Socket, count: int = 1) -> None:
    """Until the device received `count` calls."""

    async def until() -> None:
        while len(calls(socket)) < count:
            await asyncio.sleep(0)

    await asyncio.wait_for(until(), 5)


async def answered(socket: Socket, **result: str) -> None:
    """The device answers the latest call it received."""
    await received(socket)
    socket.deliver(wire.encode(wire.ToolResult(call_id=calls(socket)[-1].call_id, **result)))


async def test_a_device_offers_its_tools_in_its_room_only_with_the_risk_it_declares() -> None:
    async with home() as house:
        await house.link()
        assert house.offered() == ["device_look_toward", "device_temperature"]
        assert house.offered(ToolContext(address=Address(CHANNEL, "salon"))) == []
        assert house.offered(ToolContext(address=Address("telegram", "cuisine"))) == []
        assert house.toolbox.specs() == ()
        [look, temperature] = DeviceTools(house.links).tools_for(KITCHEN)
        assert (look.risk, temperature.risk) == (Risk.WRITE, Risk.READ)
        assert look.spec.parameters == LOOK.parameters and look.spec.description.startswith(LOOK.description)


async def test_a_device_whose_tools_were_withheld_offers_none() -> None:
    async with home() as house:
        await house.link(allowed=frozenset())
        assert house.offered() == []


async def test_a_call_runs_on_the_device_and_its_output_goes_to_the_model_journaled() -> None:
    async with home() as house:
        socket = await house.link()
        call = ToolCall("m-1", "device_look_toward", {"direction": "left"})
        running = asyncio.create_task(house.toolbox.call(call, KITCHEN))
        await answered(socket, output="turned left")
        called = await running
        [sent] = calls(socket)
        assert (sent.name, sent.arguments) == ("look_toward", {"direction": "left"})
        assert called.ok and called.output == "turned left"
        [logged] = await house.journal.history(ToolCalled)
        [completed] = await house.journal.history(ToolCompleted)
        assert (logged.name, logged.address, completed.output) == ("device_look_toward", KITCHEN.address, "turned left")


async def test_an_error_the_device_reports_fails_the_call() -> None:
    async with home() as house:
        socket = await house.link()
        running = asyncio.create_task(house.toolbox.call(ToolCall("m-1", "device_temperature"), KITCHEN))
        await answered(socket, error="no sensor")
        called = await running
        assert not called.ok and "no sensor" in called.output


async def test_a_device_that_does_not_answer_in_time_fails_the_call_and_its_late_result_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(device_tools, "TOOL_WAIT_S", 0.05)
    async with home() as house:
        socket = await house.link()
        called = await house.toolbox.call(ToolCall("m-1", "device_temperature"), KITCHEN)
        assert not called.ok and "did not answer" in called.output
        await answered(socket, output="21 °C")  # too late: ignored, the link goes on
        await settle()
        running = asyncio.create_task(house.toolbox.call(ToolCall("m-2", "device_temperature"), KITCHEN))
        await received(socket, 2)
        await answered(socket, output="22 °C")
        assert (await running).output == "22 °C"


@pytest.mark.parametrize(
    "result", [{"output": "x" * (wire.TOOL_OUTPUT_MAX + 1)}, {"error": "x" * 501}], ids=["output", "error"]
)
async def test_a_result_over_the_wire_bounds_fails_the_call_at_once_with_why(result: dict[str, str]) -> None:
    async with home() as house:
        socket = await house.link()
        running = asyncio.create_task(house.toolbox.call(ToolCall("m-1", "device_temperature"), KITCHEN))
        await received(socket)
        data = wire.encode(wire.ToolResult(call_id=calls(socket)[-1].call_id, output="ok"))
        socket.deliver({**data, "payload": {"call_id": data["payload"]["call_id"], **result}})
        called = await asyncio.wait_for(running, 1)  # not the 10 s of a device that does not answer
        assert not called.ok and "off contract" in called.output


async def test_a_device_that_leaves_during_a_call_fails_it() -> None:
    async with home() as house:
        socket = await house.link()
        running = asyncio.create_task(house.toolbox.call(ToolCall("m-1", "device_temperature"), KITCHEN))
        await received(socket)
        socket.leave()
        called = await asyncio.wait_for(running, 5)
        assert not called.ok and "left" in called.output


async def test_a_tool_two_devices_of_a_room_declare_runs_on_the_first_by_id_whichever_linked_first(
    caplog: pytest.LogCaptureFixture,
) -> None:
    robot = replace(CUISINE, id="robot-cuisine")  # after enceinte-cuisine
    looks = replace(TOOLED, device=replace(TOOLED.device, id=robot.id), tools=(LOOK,))

    async with home() as house:
        robot_socket = await house.link(robot, looks)
        speaker = await house.link()
        assert house.offered() == ["device_look_toward", "device_temperature"]
        running = asyncio.create_task(house.toolbox.call(ToolCall("m-1", "device_look_toward", UP), KITCHEN))
        await answered(speaker, output="up")
        assert (await asyncio.wait_for(running, 5)).output == "up" and not calls(robot_socket)

        del house.links[CUISINE.id]  # the speaker's link ended: the robot runs it, and that is logged
        with caplog.at_level("INFO"):
            running = asyncio.create_task(house.toolbox.call(ToolCall("m-2", "device_look_toward", UP), KITCHEN))
            await answered(robot_socket, output="up")
            assert (await asyncio.wait_for(running, 5)).ok
        assert "device_look_toward of cuisine now runs on robot-cuisine, not enceinte-cuisine" in caplog.text


async def test_a_tool_two_devices_of_a_room_declare_runs_on_the_one_the_person_speaks_through() -> None:
    robot = replace(CUISINE, id="robot-cuisine")  # after enceinte-cuisine
    looks = replace(TOOLED, device=replace(TOOLED.device, id=robot.id), tools=(LOOK,))

    async with home() as house:
        robot_socket = await house.link(robot, looks)
        speaker = await house.link()
        through_it = replace(KITCHEN, device=robot.id)
        running = asyncio.create_task(house.toolbox.call(ToolCall("m-1", "device_look_toward", UP), through_it))
        await answered(robot_socket, output="up")
        assert (await asyncio.wait_for(running, 5)).output == "up" and not calls(speaker)
