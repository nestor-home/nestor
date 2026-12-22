"""The `replies` bench: how soon after a person stops speaking does the answer start?

Each recording is replayed in real time to a voice session as a satellite's audio reaches it (`VoiceSession`): the
variant's transcription, Silero VAD and Smart Turn, then the assistant, built as the runtime builds it with the
variant's persona and spoken model, in the routing bench's living room, its map in the prompt and Assist's tools
offered (they do nothing). The synthesis is left out: the time is taken when the first words reach it, and it adds
the same to every variant (the `speech` bench measures it). The knob `anticipate` answers from the first pause, held
back until the turn ends on the same words (the voice's default), or only once Smart Turn ends the turn.

Measured: from the end of speech (the recording's energy, `turns.speech_span`) to the first words handed to the
synthesis (a turn answered before the speech is over was cut in two, counted apart); how many turns an anticipated
answer served; the model's calls per turn (an answer withdrawn because the person went on is a call for nothing). Not
measured: the synthesis, the device's audio path, Home Assistant's own fast path.

The dataset names its recordings, kept outside git:

    {"dataset": "replies", "version": 1, "audio": "<folder>"}
    {"id": "salon-on", "file": "salon-on.wav", "kind": "plain", "said": "Allume la lumière du salon."}

`kind` is `plain` (said in one go) or `pauses` (a pause inside the sentence); `said`, what is said, shown with the
results.
"""

import asyncio
import contextlib
from collections.abc import Mapping, Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from nestor.adapters.channels.satellites.settings import TurnSettings
from nestor.adapters.channels.satellites.voice.bench.turns import RATE, read_recording, speech_span
from nestor.adapters.channels.satellites.wake import Wakefulness
from nestor.adapters.models.pipecat import PipecatTranscription
from nestor.bench.errors import BenchError
from nestor.bench.metrics import percentile
from nestor.bench.ports import Knobs, Suite, Trial
from nestor.bench.suites.routing.suite import bench_home, home_tools
from nestor.bench.types import Better, Case, CaseResult, Dataset, Finding, Metric, Summary, Unit
from nestor.core import PersonId, utc_now
from nestor.core.i18n import Message
from nestor.modules.channels import Address, Assistant, InboundMessage, Reply, Sender
from nestor.modules.cognition.tools import Toolbox
from nestor.modules.conversation import Agent, Attachments, ModelChoice
from nestor.modules.home import HomeContext
from nestor.modules.household import Household
from nestor.modules.identity import Heard
from nestor.modules.journal import Journal
from nestor.modules.satellites import AUDIO_CAPTURE, AUDIO_PLAYBACK, PROTOCOL, Satellite, Wake, WakeWord
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog
from nestor.testing.satellites import SOFTWARE

NAME = "replies"
KINDS = frozenset({"plain", "pauses"})
ROOM = "salon"  # a room of the routing bench's home
LEAD_S = 0.5  # of silence before the speech, the device just woken
WAIT_S = 10.0  # after the speech, for the first words; a turn that gets none by then counts as unanswered


class ReplyKnobs(Knobs):
    anticipate: bool = TurnSettings().anticipate  # answer from the first pause, or only once the turn ends


class Replies(Suite[None, ReplyKnobs]):
    name = NAME
    description = "bench-replies-description"
    knobs = ReplyKnobs
    models = ("spoken",)
    transcription = True

    def dataset(self) -> Traversable | None:
        return None  # recordings: `--cases` names them

    def load(self, records: Sequence[Mapping[str, Any]], source: Traversable | Path) -> Dataset[None]:
        header = records[0] if records else {}
        if header.get("dataset") != NAME or not isinstance(header.get("version"), int):
            raise BenchError(Message.of("bench-replies-no-header"))
        folder = Path(str(source)).parent / str(header.get("audio", "."))
        cases = []
        for record in records[1:]:
            path = folder / str(record.get("file", ""))
            if not (record.get("kind") in KINDS and path.is_file()):
                raise BenchError(Message.of("bench-replies-bad-case", case=str(record.get("id", "?"))))
            data = {"path": str(path), "kind": record["kind"], "said": str(record.get("said", ""))}
            cases.append(Case(id=str(record["id"]), data=data))
        return Dataset(version=header["version"], cases=tuple(cases), shared=None)

    async def run(self, case: Case, shared: None, trial: Trial[ReplyKnobs]) -> Mapping[str, Any]:
        # the `voice` extra's, as all the session: listing the suites needs none of it
        from nestor.adapters.channels.satellites.voice.bench.speech import BenchSpeech, FirstWords
        from nestor.adapters.channels.satellites.voice.replay import ReplayTransport, Utterance
        from nestor.adapters.channels.satellites.voice.session import SessionSettings, VoiceSession

        transcription = trial.transcription
        if not isinstance(transcription, PipecatTranscription):
            raise BenchError(Message.of("bench-replies-no-live-transcription"))
        pcm = await asyncio.to_thread(read_recording, Path(case.data["path"]))
        _, end = speech_span(pcm)
        transport = ReplayTransport([Utterance(LEAD_S, pcm, RATE)], tail_s=WAIT_S)
        synthesis = FirstWords(transport.clock)
        assistant = _Counted(_agent(trial))
        satellite = Satellite(
            id="bench-satellite",
            model="bench",
            room=ROOM,
            capabilities=frozenset({AUDIO_CAPTURE, AUDIO_PLAYBACK}),
            token_hash="",
            paired_at=utc_now(),
            software=SOFTWARE,
            protocol=PROTOCOL,
        )
        wake = Wakefulness(
            satellite,
            Journal(MemoryEventLog()),
            lambda _: None,
            hears=True,
            awaits_answers=lambda: False,
            wake_word=lambda: WakeWord.checked("Nestor"),  # woken by its button: never heard
        )
        session = VoiceSession(
            transport,
            speech=BenchSpeech(transcription, synthesis),
            assistant=assistant,
            address=Address(NAME, ROOM),
            device=satellite.id,
            settings=SessionSettings(turns=TurnSettings(anticipate=trial.knobs.anticipate)),
            wake=wake,
        )
        await wake.audio(True)
        await wake.wake(Wake.MANUAL)  # a press of its button: the speech that follows is for the assistant
        running = asyncio.create_task(session.run())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(synthesis.started.wait(), LEAD_S + len(pcm) / RATE + WAIT_S)
        await session.stop()
        with contextlib.suppress(asyncio.CancelledError):
            await running
        first = synthesis.first
        return {
            "after_s": first[0] - (LEAD_S + end) if first else None,
            "words": first[1] if first else None,
            "ahead": assistant.ahead,
            "fresh": assistant.fresh,
        }

    def summarise(self, dataset: Dataset[None], results: Sequence[CaseResult]) -> Summary:
        kinds = {c.id: c.data["kind"] for c in dataset.cases}
        said = {c.id: c.data["said"] for c in dataset.cases}
        # words before the speech is over: the turn ended at a pause inside the sentence, cut in two
        cut = [r for r in results if r.output["after_s"] is not None and r.output["after_s"] < 0]
        answered = [r for r in results if r.output["after_s"] is not None and r.output["after_s"] >= 0]

        def latencies(kind: str | None = None) -> list[float]:
            return [r.output["after_s"] for r in answered if kind is None or kinds[r.case] == kind]

        # answered from the pause: an anticipated answer stood, and the turn's own was never asked for
        ahead = [r for r in answered if r.output["ahead"] and not r.output["fresh"]]
        calls = [r.output["ahead"] + r.output["fresh"] for r in results]
        silent = [r for r in results if r.output["after_s"] is None]

        def metric(id: str, value: float | None, unit: Unit, better: Better = Better.LOWER) -> Metric:
            return Metric(id=id, label=f"bench-replies-{id}", value=value, unit=unit, better=better)

        def finding(group: str, r: CaseResult) -> Finding:
            return Finding(group=group, case=r.case, detail=Message.of(f"{group}-detail", said=said[r.case]))

        return Summary(
            metrics=(
                metric("latency-p50", percentile(latencies(), 0.5), Unit.DURATION),
                metric("latency-p90", percentile(latencies(), 0.9), Unit.DURATION),
                metric("latency-plain-p50", percentile(latencies("plain"), 0.5), Unit.DURATION),
                metric("latency-pauses-p50", percentile(latencies("pauses"), 0.5), Unit.DURATION),
                metric("answered-ahead", len(ahead) / len(answered) if answered else None, Unit.RATIO, Better.NEITHER),
                metric("calls-per-turn", sum(calls) / len(calls) if calls else None, Unit.COUNT),
                metric("cut", len(cut), Unit.COUNT),
                metric("unanswered", len(silent), Unit.COUNT),
            ),
            findings=(
                *(finding("bench-replies-split", r) for r in cut),
                *(finding("bench-replies-silent", r) for r in silent),
            ),
        )


def _agent(trial: Trial[ReplyKnobs]) -> Agent:
    """The assistant as the runtime builds it, with the variant's persona and spoken model, in the bench's home."""
    config = trial.config
    journal = Journal(MemoryEventLog())
    household = Household(p.to_person() for p in config.household)
    home = HomeContext(bench_home(), household)
    return Agent(
        models=ModelChoice.single(trial.model("spoken")),
        persona=config.persona.to_persona(),
        journal=journal,
        household=household,
        toolbox=Toolbox(journal, tools=home_tools()),
        presence=home,
        context=[home],
        attachments=Attachments(MemoryBlobStore()),
    )


class _Counted(Assistant):
    """The assistant, counting the answers the voice asks of it: anticipated ones, and the turn's own."""

    def __init__(self, agent: Agent) -> None:
        self._agent = agent
        self.ahead = self.fresh = 0

    def identify(self, address: Address, sender: Sender) -> PersonId | None:
        return self._agent.identify(address, sender)

    def respond(self, message: InboundMessage, *, provisional: bool = False) -> Reply:
        if provisional:
            self.ahead += 1
        else:
            self.fresh += 1
        return self._agent.respond(message, provisional=provisional)

    def anticipate(self, message: InboundMessage) -> None:
        self._agent.anticipate(message)

    @property
    def voice_wait_s(self) -> float | None:
        return self._agent.voice_wait_s

    async def hear(self, address: Address, audio: bytes) -> Heard | None:
        return await self._agent.hear(address, audio)


suite = Replies()
