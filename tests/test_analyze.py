"""``longpole analyze`` reads enriched.json, writes report.json and prints the report."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.plugins import core_timeline
from longpole.report import read_report
from longpole.store import Store
from tests.support.cmake import CMakeProject
from tests.support.reports import sample_run, validate_report

RUN_ID = "20261217T101500.123Z-a1b2c3"
OLDER_ID = "20261217T091500.123Z-000001"


def _store_with_runs(tmp_path: Path, *run_ids: str) -> Path:
    """A store holding the sample run once for every id."""
    store = Store(tmp_path / "store")
    for run_id in run_ids:
        run = sample_run()
        store.write_run(replace(run, run=replace(run.run, id=run_id)))
    return store.root


def _enriched_store(tmp_path: Path, *run_ids: str) -> Path:
    """Like :func:`_store_with_runs`, with every run enriched."""
    store = _store_with_runs(tmp_path, *(run_ids or (RUN_ID,)))
    assert main(["enrich", "--store", str(store), "latest"]) == 0
    for run_id in run_ids[:-1]:
        assert main(["enrich", "--store", str(store), run_id]) == 0
    return store


def _analyze(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["analyze", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_report_is_written_valid_and_printed_as_tables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """report.json validates and reads back; stdout shows the sections; stderr one status line."""
    store = _enriched_store(tmp_path)
    capsys.readouterr()
    code, out, err = _analyze(capsys, "--store", str(store))
    directory = store / "runs" / RUN_ID
    assert code == 0
    validate_report(directory)
    report = read_report(directory)
    assert set(report.sections) == {
        "core.summary",
        "core.critical_path",
        "core.utilization",
        "core.sizes",
        "core.tests",
        "core.timeline",
    }
    assert [s.status for s in report.plugins] == ["ok"] * len(report.plugins)
    assert "slowest targets" in out
    assert "critical path" in out
    assert f"longpole: report for run {RUN_ID}: 6 sections, 0 plugins not ok" in err


def test_json_output_is_the_report_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--output-format json prints exactly what report.json holds, and nothing else."""
    store = _enriched_store(tmp_path)
    capsys.readouterr()
    code, out, _ = _analyze(capsys, "--store", str(store), "--output-format", "json")
    assert code == 0
    written = json.loads((store / "runs" / RUN_ID / "report.json").read_text("utf-8"))
    assert json.loads(out) == written


def test_top_limits_the_tables(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--top 1 keeps one row in the slowest-items tables of the report."""
    store = _enriched_store(tmp_path)
    capsys.readouterr()
    code, out, _ = _analyze(capsys, "--store", str(store), "--top", "1", "--output-format", "json")
    assert code == 0
    summary = json.loads(out)["sections"]["core.summary"]["data"]
    assert len(summary["slowest_targets"]) == 1


@pytest.mark.parametrize("top", ["0", "-1"])
def test_top_below_one_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], top: str
) -> None:
    """--top 0 would empty every table and --top -1 would drop the last row."""
    store = _enriched_store(tmp_path)
    capsys.readouterr()
    code, out, err = _analyze(capsys, "--store", str(store), "--top", top)
    assert (code, out) == (1, "")
    assert "--top must be at least 1" in err
    assert not (store / "runs" / RUN_ID / "report.json").exists()


def test_a_reference_picks_the_run_and_the_default_is_the_newest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """latest~1 and an id prefix name the older run; no reference means the newest."""
    store = _enriched_store(tmp_path, OLDER_ID, RUN_ID)
    capsys.readouterr()
    for ref, expected in (("latest~1", OLDER_ID), (OLDER_ID[:12], OLDER_ID), ("latest", RUN_ID)):
        code, out, _ = _analyze(capsys, ref, "--store", str(store), "--output-format", "json")
        assert (code, json.loads(out)["run"]["id"]) == (0, expected)
    code, out, _ = _analyze(capsys, "--store", str(store), "--output-format", "json")
    assert (code, json.loads(out)["run"]["id"]) == (0, RUN_ID)
    assert (store / "runs" / OLDER_ID / "report.json").is_file()


def test_an_upstream_failure_is_reported_and_the_file_is_still_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Enriching without core.schedule skips the critical path; the rest of the report stands."""
    store = _store_with_runs(tmp_path, RUN_ID)
    assert (
        main(
            ["enrich", "--store", str(store), "--plugins=core.*,-core.schedule,-core.critical_path"]
        )
        == 0
    )
    capsys.readouterr()
    code, out, err = _analyze(capsys, "--store", str(store))
    assert code == 1
    assert "core.critical_path skipped" in err
    assert "slowest targets" in out
    report = read_report(store / "runs" / RUN_ID)
    assert "core.critical_path" not in report.sections
    assert "core.summary" in report.sections
    validate_report(store / "runs" / RUN_ID)


def test_a_failed_timeline_is_the_only_not_ok_plugin_of_the_terminal_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The perfetto plugin does not draw the terminal, so it cannot add a skip of its own."""

    def boom(ctx: object) -> tuple[str, ...]:
        raise RuntimeError("no timeline")

    monkeypatch.setattr(core_timeline.PLUGIN, "analyze", boom)
    store = _enriched_store(tmp_path)
    capsys.readouterr()
    code, out, err = _analyze(capsys, "--store", str(store))
    assert code == 1
    assert "slowest targets" in out
    assert "core.timeline failed" in err and "core.perfetto" not in err
    assert "1 plugin not ok" in err


def test_a_run_that_was_not_enriched_says_to_run_enrich(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The usage error names the command to run first, with the run id; no report is written."""
    store = _store_with_runs(tmp_path, RUN_ID)
    code, out, err = _analyze(capsys, "--store", str(store))
    assert (code, out) == (1, "")
    assert f"run {RUN_ID} has no enriched.json; run `longpole enrich {RUN_ID}` first" in err
    assert not (store / "runs" / RUN_ID / "report.json").exists()


def test_an_empty_store_and_an_unknown_reference_are_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing to analyze is a one-line error, not a traceback."""
    code, _, err = _analyze(capsys, "--store", str(tmp_path / "store"))
    assert code == 1 and "has only 0 run" in err
    store = _enriched_store(tmp_path)
    code, _, err = _analyze(capsys, "label:nope", "--store", str(store))
    assert code == 1 and "no run labelled 'nope'" in err


def test_a_run_directory_outside_the_store_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report is written into the store, so a copy elsewhere is not analysed."""
    store = _enriched_store(tmp_path)
    elsewhere = tmp_path / "elsewhere" / RUN_ID
    elsewhere.parent.mkdir()
    shutil.copytree(store / "runs" / RUN_ID, elsewhere)
    capsys.readouterr()
    code, out, err = _analyze(capsys, str(elsewhere), "--store", str(store))
    assert (code, out) == (1, "")
    assert f"a run must be in the store {store}" in err


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_report_names_the_link_lines_in_the_critical_path(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """The chain runs link:a, gen_b.c, ..., link:b, gen_c.c; the two hand-overs name their lines."""
    store = tmp_path / "store"
    assert main(["enable", str(chain.build_dir), "--store", str(store)]) == 0
    chain.configure()
    chain.build()
    for command in ("assemble", "enrich"):
        assert main([command, "--store", str(store)]) == 0
    capsys.readouterr()
    code, out, _ = _analyze(capsys, "--store", str(store), "--output-format", "json")
    assert code == 0
    document = json.loads(out)
    validate_report(store / "runs" / document["run"]["id"])
    chains = document["sections"]["core.critical_path"]["data"]["chains"]
    build = next(c for c in chains if c["session"] == "build")
    lines = {
        re.sub(r"::@[0-9a-f]+", "", link["action"]): [
            frame["line"] for frame in link["waited"]["at"]
        ]
        for link in build["links"]
        if link["waited"]
    }
    assert lines["custom:build:gen_b.c"] == [40]
    assert lines["custom:build:gen_c.c"] == [50]
    text_code, text, _ = _analyze(capsys, "--store", str(store))
    assert text_code == 0 and "CMakeLists.txt:40" in text and "CMakeLists.txt:50" in text
