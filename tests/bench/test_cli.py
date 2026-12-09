"""`nestor bench` from the command line: list, run (live and replayed), compare, report, in the person's
language, with the alert-triage suite and its deterministic fake model (no network)."""

import subprocess
import sys
from pathlib import Path

import pytest

from nestor.bench import BenchError, Suite, Suites
from nestor.bench.results import write_run
from nestor.cli import main
from nestor.core import ContractError

from .kit import Quiz, quiz_runs, variant


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    for algorithm in ("per-alert", "batch"):
        (tmp_path / f"{algorithm}.yaml").write_text(
            f"models: {{m: {{type: language, provider: alert-triage-fake}}}}\n"
            f"bench: {{name: fake-{algorithm}, algorithm: {algorithm}}}\n"
        )
    return tmp_path


def bench(*args: str) -> int:
    return main(["bench", *args])


def test_the_installed_suites_are_listed_with_their_description(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert bench("list") == 0
    assert "alert-triage: which incoming mails match an alert" in capsys.readouterr().out


def test_a_run_prints_the_comparison_and_writes_results_reports_and_the_cache(
    here: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("run", "alert-triage", "--variant", "per-alert.yaml", "--variant", "batch.yaml") == 0
    out = capsys.readouterr().out
    assert out.startswith(
        "alert-triage: 151 cases \N{MULTIPLICATION SIGN} 2 variants \N{MULTIPLICATION SIGN} 1 repetition\n"
    )
    assert "fake-per-alert: answered by fake/word-overlap-1" in out
    runs = sorted((here / "bench-results" / "alert-triage").iterdir())
    assert [p.name.split("-", 1)[1] for p in runs] == ["compare.html", "fake-batch", "fake-per-alert"]
    assert {p.name for p in runs[1].iterdir()} == {"results.json", "report.html"}
    assert any((here / ".bench-cache").rglob("*.json"))


def test_a_replayed_run_reports_the_same_quality_and_says_it_was_replayed(
    here: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("run", "alert-triage", "--variant", "per-alert.yaml", "--results", "live")
    live = [line for line in capsys.readouterr().out.splitlines() if line.startswith("matches")]
    assert (
        bench(
            "run", "alert-triage", "--variant", "per-alert.yaml", "--replay", "--results", "again", "--concurrency", "2"
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "replayed from the cache" in out
    assert [line for line in out.splitlines() if line.startswith("matches")] == live


def test_runs_are_compared_and_reported_again_later(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench("run", "alert-triage", "--variant", "per-alert.yaml", "--variant", "batch.yaml")
    per_alert, batch = sorted(p for p in (here / "bench-results" / "alert-triage").iterdir() if p.is_dir())[::-1]
    capsys.readouterr()
    assert bench("compare", str(per_alert), str(batch / "results.json"), "--out", "both.html") == 0
    assert "fake-per-alert" in capsys.readouterr().out
    assert "<svg" in (here / "both.html").read_text()
    (per_alert / "report.html").unlink()
    assert bench("report", str(per_alert)) == 0
    out = capsys.readouterr().out
    assert "Missed matches\n" in out
    assert (per_alert / "report.html").exists()


def test_the_command_speaks_the_language_of_the_environment(here: Path, capsys: pytest.CaptureFixture[str],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setenv("LANG", "fr_FR.UTF-8")
    bench("run", "alert-triage", "--variant", "per-alert.yaml")
    out = capsys.readouterr().out
    assert "151 cas \N{MULTIPLICATION SIGN} 1 variante \N{MULTIPLICATION SIGN} 1 répétition" in out
    assert "correspondances, rappel" in out


def test_a_failure_is_said_in_words_with_status_2(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert bench("run", "nope", "--variant", "per-alert.yaml") == 2
    said = capsys.readouterr().err
    assert "nestor bench: no suite named nope (installed: " in said and "alert-triage" in said
    assert bench("run", "alert-triage", "--variant", "per-alert.yaml", "--replay") == 2
    assert "run it once without --replay" in capsys.readouterr().err
    assert bench("report", "nowhere") == 2


def test_a_repetition_count_below_one_is_refused(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        bench("run", "alert-triage", "--variant", "per-alert.yaml", "--repeat", "0")


def test_an_entry_point_that_is_not_a_suite_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    class Entry:
        name, value, dist = "broken", "pkg:thing", None

        def load(self) -> object:
            return object()

    monkeypatch.setattr("nestor.bench.catalogue.entry_points", lambda group: [Entry()])
    with pytest.raises(ContractError, match="not a nestor bench Suite"):
        Suites.installed()


def test_two_suites_cannot_share_a_name() -> None:
    suite = Suites.installed().get("alert-triage")
    assert isinstance(suite, Suite)
    with pytest.raises(ContractError, match="two suites"):
        Suites([suite, suite])
    with pytest.raises(BenchError):
        Suites().get("alert-triage")


def test_a_terminal_sees_the_cases_counted_on_one_line(
    here: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    bench("run", "alert-triage", "--variant", "per-alert.yaml")
    err = capsys.readouterr().err
    assert err.startswith("\r1/151\r2/151")
    assert err.endswith("\r151/151\n")


async def test_a_run_where_nothing_went_wrong_reports_no_case_to_read(
    here: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    [run] = await quiz_runs(here, variant(here, Quiz()))
    write_run(run, here / "quiz")
    assert bench("report", str(here / "quiz" / "results.json")) == 0
    assert "Missed" not in capsys.readouterr().out
    assert "Nothing to read" in (here / "quiz" / "report.html").read_text()


def test_the_suites_are_listed_without_the_voice_extra() -> None:
    blocked = 'import sys; sys.modules.update(dict.fromkeys(["pipecat", "aiortc", "numpy"], None))\n'
    script = blocked + "from nestor.cli import main\nsys.exit(main(['bench', 'list']))\n"
    listed = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=False)
    assert listed.returncode == 0, listed.stderr
    assert "turns:" in listed.stdout, "a suite that needs the extra is listed: it says so when it runs"
