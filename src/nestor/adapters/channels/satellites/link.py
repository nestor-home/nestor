"""The link of one paired satellite, seen from the core: a WebSocket that carries every message.

Everything the device says is checked against the wire contract and attributed to the *paired* device and room, never
to what the message claims. Observations become journal events (speech activity is only state: it changes every few
seconds), typed text becomes turns of the room's conversation, intents go out (through `RemoteBody` for the body) and
are acknowledged by id. A tool it offers (`device.tools`) runs on it when the model calls it (`call_tool`), its result
told back. What the device reports about itself goes to `reported` (the pairing service keeps it): its
software, and how it listens for the household's wake word, which `welcome` gives it. A device that may open WebRTC
(audio, or filming) is given the ICE servers to gather with in `welcome`, and fresh ones halfway through their
credentials' life (`intent.ice`, R1): its new connections take them, and it makes its voice again with them once it
rests. Its wake state (`wake`) follows
what it says (`observation.wake`, `observation.wake.cancelled`, `observation.speech.activity`) and sleeps when the link
or the audio goes down. What the device was not allowed is ignored.
"""

import asyncio
import binascii
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nestor.adapters.channels.satellites.gateway import Close, Connection
from nestor.adapters.channels.satellites.wake import SOURCE, Wakefulness
from nestor.core import Capabilities, ContractError, ProviderError, new_id
from nestor.modules.behavior import EXPRESSION, HEAD_MOTION, Behavior, Body, Expression
from nestor.modules.channels import Signal
from nestor.modules.cognition.tools import ToolFailed
from nestor.modules.journal import Journal
from nestor.modules.satellites import (
    AUDIO_CAPTURE,
    DIRECT,
    WEBRTC,
    IceServers,
    LinkEnd,
    Manifest,
    Meaning,
    Online,
    PersonDetected,
    Satellite,
    SatelliteConnected,
    SatelliteDisconnected,
    Sleep,
    UpdateStatus,
    WakeWordReport,
    WakeWords,
    wire,
)

logger = logging.getLogger(__name__)

CLOSED = {  # why the core closed a link, unless its pairing is over (`SatelliteLink.revoke` says why)
    Close.REPLACED: LinkEnd.REPLACED,
    Close.STOPPING: LinkEnd.STOPPED,
}
LEFT = frozenset({1000, 1001})  # close codes of a device that closed its link itself
LOST = {  # why a link was lost, by its close code, for whoever reads the logs
    1006: "the connection dropped without a closing handshake",
    1011: "the device did not answer the core's ping in time (L4), or an error on either side",
}


type Typed = Callable[["SatelliteLink", str], Awaitable[None]]
type Reported = Callable[[UpdateStatus | WakeWordReport], Awaitable[None]]  # what the device said about itself


class SatelliteLink(Online):
    """A welcomed device: `run` reads it until it leaves; `send` queues a message for it.

    An intent not acknowledged within `ack_timeout_s` is logged once and forgotten: the device may
    be busy or gone, the conversation never waits for it. Typed text is answered one turn at a time,
    while the link keeps reading (acknowledgements arrive during an answer).
    """

    def __init__(
        self,
        connection: Connection,
        satellite: Satellite,
        manifest: Manifest,
        journal: Journal,
        *,
        wake_words: WakeWords,
        reported: Reported,
        voice: bool = True,
        ice: IceServers = DIRECT,
        awaits_answers: Callable[[], bool] = lambda: True,
        ack_timeout_s: float = 2.0,
    ) -> None:
        """`ice`: the servers the device's WebRTC connections gather with; `awaits_answers` says, when asked, whether
        the household lets the core listen on the device for the answer to a question it said there unprompted."""
        self.satellite = satellite
        self.manifest = manifest
        self.allowed = connection.allowed  # what `welcome` says it may do: declared, not withheld, served by the core
        self.voice = voice  # the core talks with it (`welcome`): it offers its voice when allowed audio
        self._reported = reported
        self._ice = ice if self.allowed & WEBRTC else DIRECT  # only for whoever opens WebRTC
        self._wake_words = wake_words
        self._connection = connection
        self._journal = journal
        self._ack_timeout_s = ack_timeout_s
        self._unacknowledged: dict[str, tuple[float, str]] = {}
        self._outbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._typed: asyncio.Queue[str | None] = asyncio.Queue()
        self._pictures: dict[str, asyncio.Future[bytes]] = {}  # by the id of the intent that asked for each
        self._calls: dict[str, asyncio.Future[str]] = {}  # tool calls waiting for their result, by call id
        self._closed = asyncio.Event()
        self.ended = asyncio.Event()  # its end is journaled: asleep, disconnected
        self._revoked = LinkEnd.REVOKED  # why its pairing is over, once it is
        self._revoking: asyncio.Task[None] | None = None  # its close, once its pairing is over
        self.wake = Wakefulness(satellite, journal, self.send, hears=voice and AUDIO_CAPTURE in self.allowed,
                                awaits_answers=awaits_answers, wake_word=lambda: wake_words.current)  # fmt: skip

    @property
    def unacknowledged(self) -> list[str]:
        """Message types of the intents still waiting for their ack."""
        return [kind for _, kind in self._unacknowledged.values()]

    def identify(self) -> None:
        """Ask the device to make itself noticed (it declared and was allowed `device.identify`)."""
        self.send(wire.IdentifyIntent())

    def signal(self, signal: Signal) -> None:
        """Show a signal of the turn without a word (it declared and was allowed `device.acknowledge`)."""
        self.send(wire.AcknowledgeIntent(meaning=Meaning(signal.value)))

    def revoke(self, why: LinkEnd) -> None:
        self._revoked = why
        self._revoking = asyncio.create_task(self._connection.close(Close.TOKEN_REFUSED), name="satellite revoked")

    def update(self, version: str) -> None:
        """Ask the device to install `version` of its software (it was allowed `device.update`)."""
        self.send(wire.UpdateIntent(version=version))

    def send(self, message: wire.Message) -> str:
        """Queue `message` for the device; its id."""
        data = wire.encode(message)
        if self._closed.is_set():
            return data["id"]
        self._forget_overdue()
        if message.message_type.startswith("intent."):
            self._unacknowledged[data["id"]] = (time.monotonic(), message.message_type)
        self._outbox.put_nowait(data)
        return data["id"]

    async def snapshot(self, timeout_s: float) -> bytes:
        """A still picture from the device's camera (it was allowed `video.capture`): its JPEG."""
        if self._closed.is_set():
            raise ProviderError(SOURCE, f"{self.satellite.id} is not connected", transient=True)
        asked = self.send(wire.SnapshotIntent())
        picture = self._pictures[asked] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout_s):
                return await picture
        except TimeoutError:
            raise ProviderError(
                SOURCE, f"{self.satellite.id} sent no picture in {timeout_s:g} s", transient=True
            ) from None
        finally:
            self._pictures.pop(asked, None)

    async def call_tool(self, name: str, arguments: wire.Arguments) -> str:
        """Run the device's tool `name` (it was allowed `device.tools`): what it gives the model. `ToolFailed` when it
        reports an error or leaves; the caller bounds the wait (`TOOL_WAIT_S`)."""
        if self._closed.is_set():
            raise ToolFailed(f"{self.satellite.id} is not connected")
        call_id = new_id()
        result = self._calls[call_id] = asyncio.get_running_loop().create_future()
        try:
            self.send(wire.ToolCallIntent(call_id=call_id, name=name, arguments=arguments))
            return await result
        finally:
            self._calls.pop(call_id, None)

    def show(self, text: str, *, final: bool = True) -> None:
        """The assistant's words, to show: in as many `intent.text` as the protocol's size needs, cut
        between words when it can (T4). `final`: the turn ends with this message (T2), marked on its
        last piece."""
        rest = text.strip()
        while rest:
            piece = rest[: wire.SHOWN_MAX]
            if len(rest) > wire.SHOWN_MAX and (cut := piece.rfind(" ")) > 0:
                piece = piece[:cut]
            rest = rest[len(piece) :].strip()
            self.send(wire.TextIntent(text=piece, final=final and not rest))

    async def run(self, typed: Typed) -> LinkEnd:
        """Welcome the device, then read it until it leaves or `close` is called; `typed` answers each
        text it sends, in order. Why the link ended."""
        satellite = self.satellite
        allowed = tuple(sorted(self.allowed))
        wake = wire.WakeSettings.of(self._wake_words.current) if AUDIO_CAPTURE in self.allowed else None
        self.send(wire.Welcome(device_id=satellite.id, room=satellite.room, capabilities=allowed, voice=self.voice,
                               wake=wake, ice=self._ice.servers(satellite.id) or None))  # fmt: skip
        said = self.manifest
        await self._journal.publish(
            SatelliteConnected(
                source=SOURCE,
                device_id=satellite.id,
                room=satellite.room,
                model=said.device.model,
                brand=said.device.brand,
                capabilities=tuple(sorted(said.names)),
                software=said.software,
                protocol=said.protocol,
            )
        )
        writer = asyncio.create_task(self._write(), name=f"satellite {satellite.id} out")
        tasks = [asyncio.create_task(self._answer(typed), name=f"satellite {satellite.id} text")]
        if (every := self._ice.renew_s) is not None:
            tasks.append(asyncio.create_task(self._renew_ice(every), name=f"satellite {satellite.id} ice"))
        ended = LinkEnd.LOST
        try:
            ended = await self._read()
        finally:
            self._closed.set()
            for picture in self._pictures.values():  # asked, never to come
                if not picture.done():
                    picture.set_exception(ProviderError(SOURCE, f"{satellite.id} left", transient=True))
            for call in self._calls.values():
                if not call.done():
                    call.set_exception(ToolFailed(f"{satellite.id} left before answering"))
            self._outbox.put_nowait(None)
            self._typed.put_nowait(None)
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await writer
            await self.wake.sleep(Sleep.LOST)
            await self._journal.publish(
                SatelliteDisconnected(source=SOURCE, device_id=satellite.id, room=satellite.room, reason=ended)
            )
            self.ended.set()
        return ended

    async def _read(self) -> LinkEnd:
        """Read the device until the link ends; why it ended."""
        while True:
            try:
                received = await self._connection.socket.receive()
            except RuntimeError:  # closed under it from the core's side
                return CLOSED.get(closer, self._revoked) if (closer := self._connection.closed_by) else LinkEnd.LOST
            if received["type"] == "websocket.disconnect":
                if (closer := self._connection.closed_by) is not None:
                    return CLOSED.get(closer, self._revoked)
                if (code := received.get("code", 1000)) in LEFT:
                    return LinkEnd.LEFT
                logger.warning("satellite %s: link lost (%d: %s)", self.satellite.id, code, LOST.get(code, "unknown"))
                return LinkEnd.LOST
            await self._received(received.get("text"))

    async def _write(self) -> None:
        while (data := await self._outbox.get()) is not None:
            try:
                await self._connection.socket.send_text(json.dumps(data))
            except Exception:  # gone: the reader notices and ends the link
                logger.debug("satellite %s: could not send %s", self.satellite.id, data["type"])
                return

    async def _answer(self, typed: Typed) -> None:
        while (text := await self._typed.get()) is not None:
            try:
                await typed(self, text)
            except Exception:
                logger.exception("satellite %s: the typed turn failed", self.satellite.id)

    async def _received(self, text: str | None) -> None:
        data: object = None
        try:
            data = json.loads(text) if text is not None else None
            message = wire.decode(data).message
        except (ContractError, ValueError) as error:
            logger.warning("satellite %s sent an off-contract message: %s", self.satellite.id, error)
            call = self._calls.get(call_id) if (call_id := _tool_call_id(data)) else None
            if call is not None and not call.done():  # a result it cannot take: the call fails now, not at its end
                call.set_exception(ToolFailed(f"{self.satellite.id} answered off contract: {error}"))
            return
        if message.direction is not wire.Direction.TO_CORE:
            logger.warning("satellite %s sent %s, which only the core sends", self.satellite.id, message.message_type)
            return
        if (needed := wire.NEEDS.get(type(message))) is not None and needed not in self.allowed:
            logger.warning("satellite %s sent %s without %s: ignored", self.satellite.id, message.message_type, needed)
            return
        satellite = self.satellite
        match message:
            case wire.Hello():
                logger.warning("satellite %s said hello twice on one link: ignored", satellite.id)
            case wire.Ack(of=intent):
                self._unacknowledged.pop(intent, None)
            case wire.TextInput(text=typed):
                self._typed.put_nowait(typed)
            case wire.PersonObservation(count=count, confidence=confidence):
                await self._journal.publish(
                    PersonDetected(source=SOURCE, device_id=satellite.id, room=satellite.room, count=count,
                                   confidence=confidence)
                )  # fmt: skip
            case wire.WakeObservation(by=by, word=word, score=score):
                await self.wake.wake(by, word=word, score=score)
            case wire.WakeWordObservation(word=word, engine=engine, error=error):
                await self._reported(WakeWordReport(word=word, engine=engine, error=error))
            case wire.WakeCancelled():
                await self.wake.sleep(Sleep.CANCELLED)
            case wire.SpeechActivityObservation(active=active):
                self.wake.talking = active  # state for "wait for quiet", not an event: it changes every few seconds
            case wire.UpdateStatusReport(state=state, version=version, notes=notes):
                await self._reported(UpdateStatus(state, version, notes))
            case wire.SnapshotReport(of=asked, jpeg=jpeg):
                if (picture := self._pictures.get(asked)) is not None and not picture.done():
                    try:
                        picture.set_result(binascii.a2b_base64(jpeg, strict_mode=True))
                    except binascii.Error as error:
                        refused = ProviderError(SOURCE, f"{satellite.id} sent no JPEG: {error}", transient=False)
                        picture.set_exception(refused)
                else:
                    logger.warning("satellite %s sent a picture nobody asked for: ignored", satellite.id)
            case wire.ToolResult(call_id=call_id, output=output, error=error):
                call = self._calls.get(call_id)
                if call is None or call.done():  # too late, answered twice, or never asked
                    logger.warning("satellite %s answered tool call %s, which waits for nothing", satellite.id, call_id)
                elif error is not None:
                    call.set_exception(ToolFailed(f"{satellite.id}: {error}"))
                else:
                    call.set_result(output or "")

    async def _renew_ice(self, every: float) -> None:
        """Fresh credentials halfway through their life, for the connections it opens from then on, and for its voice
        once it rests (R1)."""
        while True:
            await asyncio.sleep(every)
            self.send(wire.IceIntent(servers=self._ice.servers(self.satellite.id)))

    def _forget_overdue(self) -> None:
        deadline = time.monotonic() - self._ack_timeout_s
        for intent, (sent, kind) in list(self._unacknowledged.items()):
            if sent < deadline:
                del self._unacknowledged[intent]
                logger.warning("satellite %s did not acknowledge %s %s", self.satellite.id, kind, intent)


class RemoteBody(Body):
    """A paired device's body: intents travel over its link. Expressions need `expression.emotion`,
    speech beats `motion.head`; the attitude is always sent (a speaker can show it with a light)."""

    name = "remote-body"

    def __init__(self, link: SatelliteLink) -> None:
        self._link = link
        self.capabilities = Capabilities(link.allowed & {EXPRESSION, HEAD_MOTION})
        self._behavior: Behavior | None = None
        self._closed = False

    def set_behavior(self, behavior: Behavior) -> None:
        if behavior is not self._behavior:
            self._behavior = behavior
            self._send(wire.BehaviorIntent(behavior=behavior))

    def express(self, expression: Expression) -> None:
        if EXPRESSION in self.capabilities:
            self._send(wire.ExpressionIntent(expression=expression))

    def beat(self) -> None:
        if HEAD_MOTION in self.capabilities:
            self._send(wire.BeatIntent())

    async def close(self) -> None:
        """Back to rest, then silent: intents after closing are dropped."""
        self.set_behavior(Behavior.IDLE)
        self._closed = True

    def _send(self, message: wire.Message) -> None:
        if self._closed:
            return
        try:
            self._link.send(message)
        except Exception:  # a lost device must never break the conversation
            logger.exception("could not send %s to satellite %s", message.message_type, self._link.satellite.id)


def _tool_call_id(data: object) -> str | None:
    """The call an off-contract `observation.tool.result` answers, read from what it holds: `None` for anything else."""
    if isinstance(data, dict) and data.get("type") == wire.ToolResult.message_type:
        payload = data.get("payload")
        call_id = payload.get("call_id") if isinstance(payload, dict) else None
        return call_id if isinstance(call_id, str) else None
    return None
