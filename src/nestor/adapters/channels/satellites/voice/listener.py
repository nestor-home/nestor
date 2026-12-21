"""Who is speaking, told while the speech is still being transcribed.

`VoiceListener` sits right after the transport input. It keeps the last seconds of the microphone and follows the
speech detector (its frames come back upstream): each time someone stops speaking, it hands the turn's speech so
far to the assistant to recognise the voice. By the time the transcription is final and the turn is answered (at a
pause, then at its end), the answer is usually there; the bridge waits for it a little at most, then goes on without.

It also tells the turn detection whose voice the room's speech is, for the conversation to follow one person. The
first voice answered since the wake is followed until the device sleeps (`VoiceFollowedFrame`); the next wake follows
whoever is answered first then. Each speech heard outside a turn meanwhile is compared with it once `FOLLOW_S` of it
is in, and told (`VoiceToldFrame`): below `other_below` (cosine similarity of their voiceprints), it is another
voice's. Shorter speech, or speech whose voice is not recognised, is nobody else's.
"""

import asyncio
import contextlib
import time
from collections import deque
from dataclasses import dataclass

from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    SystemFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from nestor.adapters.channels.satellites.voice.embodiment import WakeFrame
from nestor.modules.channels import Address, Assistant
from nestor.modules.identity import Heard, Vector
from nestor.modules.identity.audio import similarity

KEEP_S = 30.0  # of microphone audio: longer than any turn worth recognising
PAD_S = 0.15  # around what the detector found: the first and last syllables are soft
FOLLOW_S = 1.0  # of speech before its voice is told: the least voice recognition needs (`Voices`' `min_s`)
REUSE_S = 0.5  # a turn longer than the speech told by less than this is recognised from what told it


@dataclass
class VoiceFollowedFrame(SystemFrame):
    """The conversation follows a voice from now on (`following`), or no longer (the device sleeps)."""

    following: bool


@dataclass
class VoiceToldFrame(SystemFrame):
    """The speech heard outside a turn is another voice than the one followed (`other`), or is not, or cannot be
    told: one per speech, while a voice is followed."""

    other: bool


class VoiceListener(FrameProcessor):
    def __init__(
        self,
        assistant: Assistant,
        address: Address,
        *,
        other_below: float | None = None,
        keep_s: float = KEEP_S,
        pad_s: float = PAD_S,
    ) -> None:
        """`other_below`: the similarity under which speech is another voice than the one followed; `None` follows
        no voice."""
        super().__init__()
        self._assistant, self._address = assistant, address
        self._other_below = other_below
        self._keep_s, self._pad_s = keep_s, pad_s
        self._audio: deque[tuple[float, bytes]] = deque()  # (when each chunk ended, wall clock), oldest first
        self._open: float | None = None  # when the speech being heard started
        self._spans: list[tuple[float, float]] = []  # the turn's speech so far
        self._hearing: asyncio.Future[Heard | None] | None = None
        self._in_turn = False
        self._followed: Vector | None = None  # the voiceprint of the first voice answered since the wake
        self._telling = False  # the speech being heard is to be told
        self._checking: asyncio.Task[None] | None = None
        self._checked: tuple[float, Heard] | None = None  # the speech last told, as far as it went, and its voice
        self._other = False  # the speech last told is another voice's

    async def heard(self, wait_s: float) -> Heard | None:
        """What the voice of the turn so far tells, waiting `wait_s` at most. Asked again in the same turn (at a pause,
        then at its end), it tells the same, or what more speech tells. The first voice it tells since the wake is
        the one followed."""
        hearing = self._hearing
        if hearing is None:
            return None
        done, _ = await asyncio.wait({hearing}, timeout=wait_s)
        if not done or hearing.cancelled():  # too slow, or replaced by a recognition of more speech or a new turn
            return None
        if hearing.exception() is not None:  # recognition is a bonus: the turn goes on without it
            return None
        heard = hearing.result()
        voiceprint = heard.voiceprint if heard is not None else None
        if self._other_below is not None and self._followed is None and voiceprint is not None:
            self._followed = voiceprint
            await self.push_frame(VoiceFollowedFrame(following=True))
        return heard

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        upstream = direction is FrameDirection.UPSTREAM
        if isinstance(frame, InputAudioRawFrame):
            self._keep(frame.audio)
            self._check()
        elif isinstance(frame, VADUserStartedSpeakingFrame) and upstream:
            self._open = frame.timestamp - frame.start_secs - self._pad_s
            self._cancel_check()  # an earlier speech still being told: too late to matter
            self._telling = self._followed is not None and not self._in_turn
        elif isinstance(frame, VADUserStoppedSpeakingFrame) and upstream:
            if self._telling and self._checking is None:
                await self._tell(other=False)  # too short to tell
            if self._open is not None:
                end = frame.timestamp - frame.stop_secs + self._pad_s
                if not self._other:  # another voice's speech is no turn's: nobody to recognise in it
                    self._spans.append((self._open, end))
                    self._listen(end)
                self._open = None
        elif isinstance(frame, UserStartedSpeakingFrame) and upstream:
            # a turn starts: what was heard before (an acknowledgement, the last turn) is not part of it
            self._in_turn = True
            self._spans.clear()
            self._forget()
        elif isinstance(frame, UserStoppedSpeakingFrame) and upstream:
            self._in_turn = False
        elif isinstance(frame, WakeFrame) and not frame.awake and self._followed is not None:
            self._followed, self._telling = None, False  # asleep: the next wake follows whoever it answers first
            self._cancel_check()
            await self.push_frame(VoiceFollowedFrame(following=False))
        await self.push_frame(frame, direction)

    async def cleanup(self) -> None:
        self._cancel_check()
        if (hearing := self._forget()) is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await hearing
        await super().cleanup()

    def _forget(self) -> asyncio.Future[Heard | None] | None:
        hearing, self._hearing = self._hearing, None
        if hearing is not None:
            hearing.cancel()
        return hearing

    def _keep(self, audio: bytes) -> None:
        now = time.time()
        self._audio.append((now, audio))
        while self._audio and self._audio[0][0] < now - self._keep_s:
            self._audio.popleft()

    def _check(self) -> None:
        """Once `FOLLOW_S` of the speech being told is in, compare its voice with the one followed."""
        start = self._open
        if not self._telling or self._checking is not None or start is None:
            return
        if (end := self._audio[-1][0]) >= start + self._pad_s + FOLLOW_S:
            self._checking = self.create_task(self._compare(self._speech([(start, end)]), end))

    async def _compare(self, speech: bytes, end: float) -> None:
        try:
            heard = await self._assistant.hear(self._address, speech)
        except Exception:  # not told: nobody else's
            heard = None
        followed, below = self._followed, self._other_below
        other = False
        if heard is not None and heard.voiceprint is not None and followed is not None and below is not None:
            other = similarity(heard.voiceprint, followed) < below
        self._checking = None
        self._checked = (end, heard) if heard is not None else None
        await self._tell(other=other)

    async def _tell(self, *, other: bool) -> None:
        self._telling, self._other = False, other
        await self.push_frame(VoiceToldFrame(other=other))

    def _cancel_check(self) -> None:
        checking, self._checking = self._checking, None
        self._checked, self._other = None, False
        if checking is not None:
            checking.cancel()

    def _speech(self, spans: list[tuple[float, float]]) -> bytes:
        return b"".join(audio for ended, audio in self._audio if any(a <= ended <= b + 0.1 for a, b in spans))

    def _listen(self, end: float) -> None:
        """Recognise the turn's speech so far, replacing a recognition of less of it; a turn of only the speech just
        told, hardly longer, is what told it."""
        if self._hearing is not None:
            self._hearing.cancel()
        if self._checked is not None and len(self._spans) == 1 and end - self._checked[0] < REUSE_S:
            self._hearing = asyncio.get_running_loop().create_future()
            self._hearing.set_result(self._checked[1])
            return
        speech = self._speech(self._spans)
        self._hearing = self.create_task(self._assistant.hear(self._address, speech)) if speech else None
