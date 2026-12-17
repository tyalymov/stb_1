"""`longpole runs` lists the runs in the store and manages them."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.model import new_capture_id
from longpole.run import Run
from longpole.store import Store
from tests.support.captures import sample_capture, write_capture
from tests.support.runs import run_of

OLD = "20261031T120000.000Z-000001"
NEW = "20261031T120100.000Z-000002"


def _with(run: Run, **header: object) -> Run:
    """The run with fields of its header replaced."""
    return replace(run, run=replace(run.run, **header))


def _store(tmp_path: Path) -> Path:
    """A store with two runs from two trees, the newer one labelled."""
    store = Store(tmp_path / "store")
    store.write_run(_with(run_of(run_id=OLD), build_dir="/elsewhere/build"))
    store.write_run(_with(run_of(run_id=NEW), labels=("ci:42",)))
    return store.root


def test_listing_shows_every_run_with_its_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Runs are listed oldest first, with their tree when there are several."""
    assert main(["runs", "--store", str(_store(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert out.index(OLD) < out.index(NEW)
    assert "    /elsewhere/build\n" in out, "the tree follows on its own indented line"
    assert "ci:42" in out
    assert "2026-10-31 12:01" in out


def test_listing_names_the_last_stage_done(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An enriched run is listed as enrich, a fresh one as assemble."""
    store = _store(tmp_path)
    assert main(["enrich", NEW, "--store", str(store)]) == 0
    capsys.readouterr()
    assert main(["runs", "--store", str(store), "--output-format", "json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [entry["stages"] for entry in listed] == [["assemble"], ["assemble", "enrich"]]


def test_filters_by_label_and_age(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--label keeps labelled runs; --since keeps recent runs; bad ages fail."""
    store = Store(tmp_path / "store")
    store.write_run(run_of(run_id="20200101T000000.000Z-000001"))
    store.write_run(
        _with(run_of(run_id=new_capture_id(datetime.now(UTC))), labels=("ci:42",)),
    )
    root = str(store.root)
    assert main(["runs", "--label", "ci:42", "--store", root, "--output-format", "json"]) == 0
    assert [e["labels"] for e in json.loads(capsys.readouterr().out)] == [["ci:42"]]
    assert main(["runs", "--since", "1h", "--store", root, "--output-format", "json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1 and listed[0]["labels"] == ["ci:42"]
    assert main(["runs", "--since", "yesterday", "--store", root]) == 1


def test_empty_store_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A store without runs is reported, not an error."""
    assert main(["runs", "--store", str(tmp_path / "none")]) == 0
    assert "no runs in" in capsys.readouterr().out


def test_show_prints_the_header_and_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The show action prints a table, or JSON with counts and stages."""
    store = _store(tmp_path)
    assert main(["runs", "show", "latest", "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert NEW in out
    assert "/b" in out
    assert main(["runs", "show", "latest~1", "--store", str(store), "--output-format", "json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["run_id"] == OLD
    assert document["build_dir"] == "/elsewhere/build"
    assert document["stages"] == ["assemble"]
    assert document["commands"] == 0


def test_show_lists_stage_warnings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """What assemble noticed is shown under its stage."""
    store = Store(tmp_path / "store")
    store.write_run(replace(run_of(run_id=NEW), warnings=("two builds in one tree",)))
    assert main(["runs", "show", "--store", str(store.root)]) == 0
    assert "assemble warning: two builds in one tree" in capsys.readouterr().out
    assert main(["runs", "show", "--store", str(store.root), "--output-format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["warnings"] == {
        "assemble": ["two builds in one tree"]
    }


def test_show_of_nothing_fails(tmp_path: Path) -> None:
    """A reference that names no run is an error."""
    assert main(["runs", "show", "nope", "--store", str(_store(tmp_path))]) == 1


def test_show_reads_only_the_run_it_shows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A malformed run elsewhere in the store does not break show."""
    store = _store(tmp_path)
    (store / "runs" / OLD / "run.json").write_text("{", encoding="utf-8")
    assert main(["runs", "show", NEW, "--store", str(store)]) == 0
    assert NEW in capsys.readouterr().out
    assert main(["runs", "show", OLD, "--store", str(store)]) == 1
    assert "not JSON" in capsys.readouterr().err


def test_listing_marks_a_broken_run_and_goes_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A malformed run.json shows up with a problem, as a broken capture does."""
    store = _store(tmp_path)
    (store / "runs" / OLD / "run.json").write_text("{", encoding="utf-8")
    assert main(["runs", "--store", str(store)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith(OLD) and "(problem: " in line for line in lines)
    assert any(line.startswith(NEW) and "problem" not in line for line in lines)
    assert main(["runs", "--store", str(store), "--output-format", "json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [entry["problem"] is None for entry in listed] == [False, True]


def test_show_refuses_a_run_directory_outside_the_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """As analyze and enrich do: a directory must be one of the store's runs."""
    store = _store(tmp_path)
    other = Store(tmp_path / "other")
    other.write_run(run_of(run_id=NEW))
    assert main(["runs", "show", str(other.runs_dir / NEW), "--store", str(store)]) == 1
    assert "must be in the store" in capsys.readouterr().err


def test_prune_deletes_old_runs_and_needs_a_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--keep 1 removes the older run and names it; prune alone is a usage error."""
    store = _store(tmp_path)
    assert main(["runs", "prune", "--store", str(store)]) == 1
    assert "give --keep" in capsys.readouterr().err
    assert main(["runs", "prune", "--keep", "1", "--store", str(store)]) == 0
    assert capsys.readouterr().out.strip() == OLD
    assert main(["runs", "--store", str(store), "--output-format", "json"]) == 0
    assert [e["run_id"] for e in json.loads(capsys.readouterr().out)] == [NEW]


def test_prune_by_age_and_leaves_captures_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--older-than drops the old runs; captures stay in the store."""
    store = Store(tmp_path / "store")
    write_capture(store, sample_capture(capture_id="20200101T000000.000Z-000001"))
    store.write_run(run_of(run_id="20200101T000000.000Z-000002"))
    assert main(["runs", "prune", "--older-than", "1d", "--store", str(store.root)]) == 0
    assert capsys.readouterr().out.strip() == "20200101T000000.000Z-000002"
    assert [s.capture_id for s in store.summaries()] == ["20200101T000000.000Z-000001"]
    assert store.run_summaries() == []


def test_prune_refuses_a_negative_keep_and_deletes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--keep -1 would otherwise delete every run."""
    store = _store(tmp_path)
    assert main(["runs", "prune", "--keep", "-1", "--store", str(store)]) == 1
    assert "--keep must not be negative" in capsys.readouterr().err
    assert main(["runs", "--store", str(store), "--output-format", "json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
