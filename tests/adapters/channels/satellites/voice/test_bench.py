"""The voice's benches. `turns` replays recordings through the voice's own end of turn: a complete sentence ends shortly
after its speech, one left hanging waits for Smart Turn's longer silence. Both refuse a dataset they cannot read."""

import json
import shutil
from pathlib import Path

import pytest

from nestor.adapters.channels.satellites.voice.bench.replies import Replies
from nestor.adapters.channels.satellites.voice.bench.turns import Turns
from nestor.bench import BenchError
from nestor.bench.recording import Cache
from nestor.bench.runner import Plan, read_dataset, run_suite
from nestor.bench.variants import load_variant
from nestor.testing.i18n import EchoLocalizer
from tests.bench.suites.voice.test_suites import EARS, PLUGINS

from .audio import RECORDINGS, SPEAKER, _manifest, needs_recordings

SAID = {"complet-03": ("plain", True), "incomplet-01": ("plain", False)}


@needs_recordings(*SAID)
async def test_a_complete_sentence_ends_soon_after_it_and_one_left_hanging_waits(tmp_path: Path) -> None:
    lines: list[dict[str, object]] = [{"dataset": "turns", "version": 1, "audio": "."}]
    for case, (kind, complete) in SAID.items():
        shutil.copy(RECORDINGS / SPEAKER / _manifest()[case]["file"], tmp_path / f"{case}.wav")
        lines.append({"id": case, "file": f"{case}.wav", "kind": kind, "complete": complete})
    cases = tmp_path / "cases.jsonl"
    cases.write_text("".join(json.dumps(line) + "\n" for line in lines))
    variant = tmp_path / "variant.yaml"
    variant.write_text("models:\n" + EARS + "bench: {incomplete_stop_s: 1.5}\n")

    suite = Turns()
    dataset, info = read_dataset(suite, cases)
    (run,) = await run_suite(
        suite,
        dataset,
        info,
        [load_variant(variant, suite, PLUGINS, EchoLocalizer(), environ={})],
        Plan(),
        Cache(tmp_path / "cache"),
    )

    after = {r.case: r.output["after_s"] for r in run.results}
    assert 0 < after["complet-03"] < 0.6, "« Allume la lumière du salon. » is answered at once"
    assert after["incomplet-01"] > 1.2, "« Est-ce que tu pourrais… » waits for the rest"
    assert all(r.output["early"] == 0 for r in run.results)


def test_a_case_without_its_recording_or_its_kind_is_refused(tmp_path: Path) -> None:
    cases = tmp_path / "cases.jsonl"
    header = {"dataset": "turns", "version": 1, "audio": "."}
    (tmp_path / "a.wav").write_bytes(b"")
    for case in ({"id": "a", "file": "a.wav", "kind": "chatter", "complete": True}, {"id": "b", "file": "b.wav",
                 "kind": "plain", "complete": True}):  # fmt: skip
        cases.write_text(f"{json.dumps(header)}\n{json.dumps(case)}\n")
        with pytest.raises(BenchError) as refused:
            read_dataset(Turns(), cases)
        assert refused.value.message.id == "bench-turns-bad-case"


def test_a_replies_case_without_its_recording_or_its_kind_is_refused(tmp_path: Path) -> None:
    cases = tmp_path / "cases.jsonl"
    header = {"dataset": "replies", "version": 1, "audio": "."}
    (tmp_path / "a.wav").write_bytes(b"")
    for case in ({"id": "a", "file": "a.wav", "kind": "reading"}, {"id": "b", "file": "b.wav", "kind": "plain"}):
        cases.write_text(f"{json.dumps(header)}\n{json.dumps(case)}\n")
        with pytest.raises(BenchError) as refused:
            read_dataset(Replies(), cases)
        assert refused.value.message.id == "bench-replies-bad-case"
