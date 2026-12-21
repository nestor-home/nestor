"""The media path of satellites (`MediaRelay`): a session a person opened, relayed by the core with aiortc.

The core asks the device over its link (`intent.media.open`); the device connects to the core
(`POST /satellites/{device_id}/media`, its token and the session's id), sending its camera's video when the session
has it, and for a call its microphone while it plays what the core sends back. The core relays the device's tracks to
the person's browser, and for a call the browser's microphone to the device. The device and the browser never reach
each other, and nothing is written to disk. Both connections gather with the core's ICE servers (R2); one that is not up
`ESTABLISH_S` after its offer is answered ends the session as `unreachable`.
"""

import asyncio
import fractions
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import av
from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaRelay as TrackRelay
from aiortc.mediastreams import MediaStreamError

from nestor.adapters.channels.satellites.link import SatelliteLink
from nestor.adapters.channels.satellites.rtc import Reached, configuration, ended, established
from nestor.core import Capability, ProviderError
from nestor.modules.satellites import CORE_PEER, IceServers, MediaEnd, MediaRelay, MediaUnreachable, wire
from nestor.modules.satellites.media import Ended

logger = logging.getLogger(__name__)

PROVIDER = "satellites"
OFFER_WAIT_S = 30.0  # the device connects within this once asked: ICE gathering alone takes seconds on some hosts
SNAPSHOT_WAIT_S = 10.0
SAMPLE_RATE = 48_000
FRAME_SAMPLES = 960  # 20 ms


class Forwarded(MediaStreamTrack):
    """The audio the core plays on a device in a call: the browser's microphone once it is there, silence until. The
    silence has the layout of what aiortc decodes (stereo): the encoder takes the layout of the first frame it gets."""

    kind = "audio"

    def __init__(self) -> None:
        super().__init__()
        self.source: MediaStreamTrack | None = None
        self._pts = 0
        self._next = time.monotonic()

    async def recv(self) -> av.AudioFrame:
        if self.source is not None:
            try:
                heard = await self.source.recv()
                if isinstance(heard, av.AudioFrame):
                    return heard
            except MediaStreamError:
                self.source = None
        self._next = max(self._next, time.monotonic()) + FRAME_SAMPLES / SAMPLE_RATE  # no burst after the source
        await asyncio.sleep(max(0.0, self._next - time.monotonic()))
        frame = av.AudioFrame(format="s16", layout="stereo", samples=FRAME_SAMPLES)
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        frame.sample_rate, frame.pts, frame.time_base = SAMPLE_RATE, self._pts, fractions.Fraction(1, SAMPLE_RATE)
        self._pts += FRAME_SAMPLES
        return frame


@dataclass(slots=True)
class _Session:
    id: str
    device_id: str
    video: bool
    audio: bool
    device: asyncio.Future[RTCPeerConnection]  # the device's connection, once it offered
    up: asyncio.Future[bool]  # whether the device's connection came up in time (`ESTABLISH_S`)
    tracks: list[MediaStreamTrack] = field(default_factory=list)  # what the device sends
    played: Forwarded | None = None  # what the device plays, in a call
    viewer: RTCPeerConnection | None = None
    watching: set[asyncio.Task[None]] = field(default_factory=set)  # each connection, until it ends


class SatelliteMedia(MediaRelay):
    """`links` are the channel's (device id → its link while it is up); both connections of a session gather with
    `ice` (R2); `on_call` hears a call start on a device, so that its voice session ends: none starts again while
    `calling` says so."""

    def __init__(
        self,
        links: Mapping[str, SatelliteLink],
        *,
        ice: IceServers,
        on_call: Callable[[SatelliteLink], Awaitable[None]] | None = None,
        offer_wait_s: float = OFFER_WAIT_S,
    ) -> None:
        self._links, self._on_call, self._offer_wait_s, self._ice = links, on_call, offer_wait_s, ice
        self._relay = TrackRelay()
        self._sessions: dict[str, _Session] = {}
        self._ended: Ended | None = None

    def on_ended(self, ended: Ended) -> None:
        self._ended = ended

    def calling(self, device_id: str) -> bool:
        """Whether a call goes through the device now: nothing it hears may reach the assistant."""
        return any(s.device_id == device_id and s.audio for s in self._sessions.values())

    def linked(self, device_id: str) -> frozenset[Capability] | None:
        link = self._links.get(device_id)
        return link.allowed if link else None

    async def start(
        self, session_id: str, device_id: str, *, video: bool, audio: bool, max_s: int, offer: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        link = self._links.get(device_id)
        if link is None:
            raise ProviderError(PROVIDER, f"{device_id} is not connected", transient=True)
        loop = asyncio.get_running_loop()
        session = self._sessions[session_id] = _Session(
            session_id, device_id, video, audio, loop.create_future(), loop.create_future()
        )
        if audio and self._on_call is not None:
            await self._on_call(link)
        link.send(wire.MediaOpenIntent(session=session_id, video=video, audio=audio, max_s=max_s))
        try:
            async with asyncio.timeout(self._offer_wait_s):
                await session.device
            up = await session.up  # the person waits for a device it can reach
        except TimeoutError:
            raise ProviderError(
                PROVIDER, f"{device_id} did not connect in {self._offer_wait_s:g} s", transient=True
            ) from None
        except asyncio.CancelledError:
            if (current := asyncio.current_task()) is not None and current.cancelling():
                raise  # the person left
            raise ProviderError(PROVIDER, f"{device_id} left while it connected", transient=True) from None
        if not up:
            raise MediaUnreachable(device_id, wire.ESTABLISH_S)
        viewer = session.viewer = RTCPeerConnection(configuration(self._ice.servers(CORE_PEER)))
        self._watch(viewer, session, MediaEnd.CLOSED)
        if audio:

            @viewer.on("track")
            def heard(track: MediaStreamTrack) -> None:
                if track.kind == "audio" and session.played is not None:
                    session.played.source = track

        await viewer.setRemoteDescription(RTCSessionDescription(sdp=offer["sdp"], type=offer["type"]))
        for track in session.tracks:
            viewer.addTrack(self._relay.subscribe(track, buffered=False))  # live: a late frame is dropped
        await viewer.setLocalDescription(await viewer.createAnswer())
        return {"sdp": viewer.localDescription.sdp, "type": viewer.localDescription.type}

    async def device_offer(self, device_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """The device connects for its session `body["session"]` (`{session, sdp, type}`); `PermissionError` when no
        session of this device waits for it."""
        session = self._sessions.get(str(body.get("session", "")))
        if session is None or session.device_id != device_id or session.device.done():
            raise PermissionError("no session of this device waits for its connection")
        connection = RTCPeerConnection(configuration(self._ice.servers(CORE_PEER)))

        @connection.on("track")
        def received(track: MediaStreamTrack) -> None:
            if (track.kind == "video" and session.video) or (track.kind == "audio" and session.audio):
                session.tracks.append(track)

        try:
            await connection.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type=body["type"]))
            if session.audio:
                session.played = Forwarded()
                connection.addTrack(session.played)
            await connection.setLocalDescription(await connection.createAnswer())
        except BaseException:
            await connection.close()
            raise
        if session.device.done():  # given up meanwhile: too late
            await connection.close()
            raise PermissionError("this session ended before the device connected")
        self._watch(connection, session, MediaEnd.DEVICE_LEFT, up=session.up)
        session.device.set_result(connection)
        return {"sdp": connection.localDescription.sdp, "type": connection.localDescription.type}

    async def stop(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        if link := self._links.get(session.device_id):
            link.send(wire.MediaCloseIntent(session=session_id))
        for watching in session.watching:
            if watching is not asyncio.current_task():  # stopped by what it watched: it ends by itself
                watching.cancel()
        if session.device.done() and not session.device.cancelled():
            await session.device.result().close()
        else:
            session.device.cancel()
        session.up.cancel()
        if session.viewer is not None:
            await session.viewer.close()

    async def left(self, device_id: str, why: MediaEnd) -> None:
        """The device's link went down: its sessions end, for `why`."""
        for session in [s for s in self._sessions.values() if s.device_id == device_id]:
            await self._end(session.id, why)

    async def snapshot(self, device_id: str) -> bytes:
        link = self._links.get(device_id)
        if link is None:
            raise ProviderError(PROVIDER, f"{device_id} is not connected", transient=True)
        return await link.snapshot(SNAPSHOT_WAIT_S)

    async def close(self) -> None:
        for session_id in list(self._sessions):
            await self.stop(session_id)

    def _watch(
        self,
        connection: RTCPeerConnection,
        session: _Session,
        gone: MediaEnd,
        *,
        up: asyncio.Future[bool] | None = None,
    ) -> None:
        """End the session with `connection`: `gone` once it was up, `unreachable` when it is not up in time. With
        `up`, whether it came up is told there instead, to whoever waits on it to answer the person (`start`)."""

        async def watching() -> None:
            reached = await established(connection)
            if up is not None and not up.done():
                up.set_result(reached is Reached.UP)
                if reached is not Reached.UP:  # `start` refuses the person, which ends the session
                    return
            if reached is Reached.UP:
                await ended(connection)
                await self._end(session.id, gone)
            elif reached is Reached.UNREACHABLE:  # not up in time; closed here before (CLOSED), the session stops
                await self._end(session.id, MediaEnd.UNREACHABLE)

        task = asyncio.create_task(watching(), name=f"media session {session.id}")
        session.watching.add(task)
        task.add_done_callback(session.watching.discard)

    async def _end(self, session_id: str, reason: MediaEnd) -> None:
        if session_id not in self._sessions:
            return
        if self._ended is not None:
            await self._ended(session_id, reason)  # the sessions' service journals it and calls `stop`
        logger.info("media session %s ended: %s", session_id, reason)
