"""The `turns` bench: when does the voice of the satellites decide that a person is done speaking?

Each recording is replayed, 20 ms at a time as a device sends it, through what the voice runs (`voice/turns.py`): Silero
VAD, then Smart Turn v3 asked at each pause the VAD reports, and the turn given anyway after a longer silence when Smart
Turn judges it incomplete. A variant's `bench` section sets `TurnSettings`. The replay runs on a clock of its own,
faster than real time; Smart Turn's inference is timed on this machine. A recording is one turn: an end before its
speech is over cuts a sentence in two turns.

Measured: the share of sentences with pauses (hesitations, corrections) cut in two, the latency from the end of speech
to the end of the turn, how long a sentence left hanging waits, and the inference time. Not measured: the
transcription's own wait (the turn also waits for its final words), and speech the device's microphone adds noise to.

The dataset names its recordings, kept outside git (biometric data for a person's own voice):

    {"dataset": "turns", "version": 1, "audio": "<folder>"}
    {"id": "hesitation-01", "file": "hesitation-01.wav", "kind": "pauses", "complete": true}

`kind` is `plain` (said in one go), `pauses` (a sentence with pauses inside), or `reading` (long read passages, where
an end between two sentences is not a fault: they count the ends per minute of speech). `complete`: false for a
sentence left hanging, where the turn should wait.
"""

import asyncio
import time
import wave
from collections.abc import Mapping, Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from nestor.adapters.channels.satellites.settings import TurnSettings
from nestor.bench.errors import BenchError
from nestor.bench.metrics import percentile
from nestor.bench.ports import Knobs, Suite, Trial
from nestor.bench.types import Better, Case, CaseResult, Dataset, Finding, Metric, Summary, Unit
from nestor.core.i18n import Message

if TYPE_CHECKING:
    import numpy as np

NAME = "turns"
KINDS = frozenset({"plain", "pauses", "reading"})
RATE = 16000
CHUNK_S = 0.02  # what a device sends at once
LEAD_S = 0.5  # of silence before each recording
EARLY_S = 0.1  # an end this much before the speech's end cuts it; less is the energy detector's margin
VOICE = TurnSettings()
_SIMULATING = asyncio.Lock()  # Smart Turn reads a clock shared by the whole process: one replay at a time


class TurnKnobs(Knobs):
    """`TurnSettings` of the voice, the voice's own by default."""

    vad_start_s: float = VOICE.vad_start_s
    vad_stop_s: float = VOICE.vad_stop_s
    incomplete_stop_s: float = VOICE.incomplete_stop_s


class Turns(Suite[None, TurnKnobs]):
    name = NAME
    description = "bench-turns-description"
    knobs = TurnKnobs
    models = ()

    def dataset(self) -> Traversable | None:
        return None  # recordings of people: `--cases` names them

    def load(self, records: Sequence[Mapping[str, Any]], source: Traversable | Path) -> Dataset[None]:
        header = records[0] if records else {}
        if header.get("dataset") != NAME or not isinstance(header.get("version"), int):
            raise BenchError(Message.of("bench-turns-no-header"))
        folder = Path(str(source)).parent / str(header.get("audio", "."))
        cases = []
        for record in records[1:]:
            path = folder / str(record.get("file", ""))
            if not (record.get("kind") in KINDS and isinstance(record.get("complete"), bool) and path.is_file()):
                raise BenchError(Message.of("bench-turns-bad-case", case=str(record.get("id", "?"))))
            data = {"path": str(path), "kind": record["kind"], "complete": record["complete"]}
            cases.append(Case(id=str(record["id"]), data=data))
        return Dataset(version=header["version"], cases=tuple(cases), shared=None)

    async def run(self, case: Case, shared: None, trial: Trial[TurnKnobs]) -> Mapping[str, Any]:
        import numpy as np  # the `voice` extra's, as all the replay: listing the suites needs none of it

        pcm = await asyncio.to_thread(read_recording, Path(case.data["path"]))
        start, end = speech_span(pcm)
        tail_s = trial.knobs.incomplete_stop_s + 2.0
        padded = np.concatenate([np.zeros(int(LEAD_S * RATE), np.int16), pcm, np.zeros(int(tail_s * RATE), np.int16)])
        async with _SIMULATING:
            ends, inference = await _replay(padded, trial.knobs)
        speech_ends = LEAD_S + end
        after = [t - speech_ends for t in ends if t >= speech_ends - EARLY_S]
        return {
            "speech_s": end - start,
            "early": sum(t < speech_ends - EARLY_S for t in ends),
            "after_s": after[0] if after else None,
            "inference_s": inference,
        }

    def summarise(self, dataset: Dataset[None], results: Sequence[CaseResult]) -> Summary:
        kinds = {c.id: c.data["kind"] for c in dataset.cases}
        complete = {c.id: c.data["complete"] for c in dataset.cases}

        def of(kind: str) -> list[CaseResult]:
            return [r for r in results if kinds[r.case] == kind]

        def cut(rs: list[CaseResult]) -> float | None:
            return sum(r.output["early"] > 0 for r in rs) / len(rs) if rs else None

        latencies = [
            r.output["after_s"]
            for r in results
            if complete[r.case] and kinds[r.case] != "reading" and r.output["after_s"] is not None
        ]
        hanging = [r.output["after_s"] for r in results if not complete[r.case] and r.output["after_s"] is not None]
        reading = of("reading")
        minutes = sum(r.output["speech_s"] for r in reading) / 60
        early_reading = sum(r.output["early"] for r in reading)
        never_ended = sum(
            r.output["after_s"] is None for r in results if complete[r.case] and kinds[r.case] != "reading"
        )
        inference = [s for r in results for s in r.output["inference_s"]]

        def metric(id: str, value: float | None, unit: Unit, better: Better = Better.LOWER) -> Metric:
            return Metric(id=id, label=f"bench-turns-{id}", value=value, unit=unit, better=better)

        return Summary(
            metrics=(
                metric("cut-pauses", cut(of("pauses")), Unit.RATIO),
                metric("cut-plain", cut(of("plain")), Unit.RATIO),
                metric("ends-per-minute-reading", early_reading / minutes if minutes else None, Unit.COUNT),
                metric("latency-p50", percentile(latencies, 0.5), Unit.DURATION),
                metric("latency-p90", percentile(latencies, 0.9), Unit.DURATION),
                metric("never-ended", never_ended, Unit.COUNT),
                metric("hanging-wait-p50", percentile(hanging, 0.5), Unit.DURATION, Better.NEITHER),
                metric("inference-p50", percentile(inference, 0.5), Unit.DURATION),
            ),
            findings=tuple(
                Finding(
                    group="bench-turns-cut",
                    case=r.case,
                    detail=Message.of("bench-turns-cut-detail", ends=r.output["early"]),
                )
                for r in results
                if r.output["early"] and kinds[r.case] != "reading"
            ),
        )


async def _replay(pcm: "np.ndarray", knobs: TurnKnobs) -> tuple[list[float], list[float]]:
    """When the voice ends a turn while `pcm` plays, on the replay's clock, and how long each Smart Turn call took."""
    from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
    from pipecat.audio.turn.smart_turn import base_smart_turn
    from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
    from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.audio.vad.vad_analyzer import VADParams, VADState

    now = 0.0
    clock = SimpleNamespace(monotonic=lambda: now, perf_counter=time.perf_counter, time=lambda: now)
    real, base_smart_turn.time = base_smart_turn.time, clock  # ty: ignore[invalid-assignment]
    detector = VADParams(start_secs=knobs.vad_start_s, stop_secs=knobs.vad_stop_s)
    vad = SileroVADAnalyzer(sample_rate=RATE, params=detector)
    vad.set_sample_rate(RATE)
    turns = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=knobs.incomplete_stop_s))
    turns.set_sample_rate(RATE)
    ends: list[float] = []
    inference: list[float] = []
    speaking = in_turn = False
    step = int(CHUNK_S * RATE)
    try:
        for i in range(0, len(pcm) - step + 1, step):
            now = (i + step) / RATE
            chunk = pcm[i : i + step].tobytes()
            state = await vad.analyze_audio(chunk)
            if state is VADState.SPEAKING and not speaking:
                speaking = in_turn = True
                turns.update_vad_start_secs(knobs.vad_start_s)
            elif state is VADState.QUIET and speaking:
                speaking = False
                started = time.perf_counter()
                verdict, _ = await turns.analyze_end_of_turn()
                inference.append(time.perf_counter() - started)
                if verdict is EndOfTurnState.COMPLETE and in_turn:
                    ends.append(now)
                    in_turn = False
            if turns.append_audio(chunk, speaking) is EndOfTurnState.COMPLETE and in_turn:
                ends.append(now)
                in_turn = False
    finally:
        base_smart_turn.time = real
        await vad.cleanup()
        await turns.cleanup()
    return ends, inference


def read_recording(path: Path) -> "np.ndarray":
    import numpy as np

    with wave.open(str(path), "rb") as file:
        if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
            raise BenchError(Message.of("bench-turns-bad-audio", path=str(path)))
        pcm = np.frombuffer(file.readframes(file.getnframes()), dtype=np.int16).copy()
    clicks = int(0.1 * RATE)  # opening and closing a microphone stream click at both ends of a recording
    pcm[:clicks] = 0
    pcm[-clicks:] = 0
    return pcm


def speech_span(pcm: "np.ndarray", margin_db: float = 12.0) -> tuple[float, float]:
    """Where speech starts and ends: 20 ms frames louder than the recording's own floor (its quietest tenth), give or
    take 0.3 s on a soft ending."""
    import numpy as np

    frame = int(CHUNK_S * RATE)
    n = len(pcm) // frame
    x = pcm[: n * frame].astype(np.float64).reshape(n, frame) / 32768.0
    db = 20 * np.log10(np.sqrt((x**2).mean(axis=1)) + 1e-12)
    heard = db[db > -120]  # leaving out the clicks cut to digital silence
    loud = np.flatnonzero(db > (np.percentile(heard, 10) if heard.size else -120) + margin_db)
    if not loud.size:
        return 0.0, n * CHUNK_S
    return float(loud[0] * CHUNK_S), float((loud[-1] + 1) * CHUNK_S)


suite = Turns()
