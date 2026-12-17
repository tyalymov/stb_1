"""`longpole runs` lists the store and manages it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.commands.options import duration
from longpole.model import new_capture_id
from longpole.store import Store
from tests.support.captures import sample_capture, write_capture


def _store(tmp_path: Path) -> Path:
    """A store with two runs from two trees, the newer one labelled."""
    store = Store(tmp_path / "store")
    write_capture(
        store,
        sample_capture(
            capture_id="20261031T120000.000Z-000001",
            build_dir="/elsewhere/build",
        ),
    )
    write_capture(
        store,
        sample_capture(
            capture_id="20261031T120100.000Z-000002",
            labels=("ci:42",),
        ),
    )
    return store.root


def test_duration_parses_minutes_hours_and_days() -> None:
    """Ages read as a number and a unit; anything else is a usage error."""
    assert duration("90m") == timedelta(minutes=90)
    assert duration("12h") == timedelta(hours=12)
    assert duration("7d") == timedelta(days=7)
    with pytest.raises(Exception, match="not an age"):
        duration("soon")


def test_listing_shows_every_run_with_its_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every run in the store is listed, oldest first, with its tree when there are several."""
    assert main(["captures", "--store", str(_store(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert out.index("20261031T120000.000Z-000001") < out.index("20261031T120100.000Z-000002")
    assert "    /elsewhere/build\n" in out, "the tree follows on its own indented line"
    assert "ci:42" in out
    assert "2026-10-31 12:01" in out


def test_filters_by_label_and_age(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--label keeps labelled runs; --since keeps runs captured within the age; bad ages fail."""
    store = Store(tmp_path / "store")
    write_capture(
        store,
        sample_capture(capture_id="20200101T000000.000Z-000001"),
    )
    fresh = datetime.now(UTC)
    write_capture(
        store,
        sample_capture(
            capture_id=new_capture_id(fresh),
            labels=("ci:42",),
        ),
    )
    assert (
        main(
            ["captures", "--label", "ci:42", "--store", str(store.root), "--output-format", "json"]
        )
        == 0
    )
    assert [e["labels"] for e in json.loads(capsys.readouterr().out)] == [["ci:42"]]
    assert (
        main(["captures", "--since", "1h", "--store", str(store.root), "--output-format", "json"])
        == 0
    )
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1 and listed[0]["labels"] == ["ci:42"]
    assert main(["captures", "--since", "yesterday", "--store", str(store.root)]) == 1


def test_show_prints_the_manifest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The show action prints the manifest as a table, or as JSON with the step count."""
    store = _store(tmp_path)
    assert main(["captures", "show", "latest", "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert "20261031T120100.000Z-000002" in out
    assert "/work/project/build" in out
    assert (
        main(["captures", "show", "latest~1", "--store", str(store), "--output-format", "json"])
        == 0
    )
    document = json.loads(capsys.readouterr().out)
    assert document["capture_id"] == "20261031T120000.000Z-000001"
    assert document["steps"] == 8
    assert document["has_graph"] is True


def test_prune_deletes_old_runs_and_needs_a_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pruning with --keep 1 removes the older run and names it; prune alone is a usage error."""
    store = _store(tmp_path)
    assert main(["captures", "prune", "--store", str(store)]) == 1
    assert "give --keep" in capsys.readouterr().err
    assert main(["captures", "prune", "--keep", "1", "--store", str(store)]) == 0
    assert capsys.readouterr().out.strip() == "20261031T120000.000Z-000001"
    assert main(["captures", "--store", str(store), "--output-format", "json"]) == 0
    assert [e["capture_id"] for e in json.loads(capsys.readouterr().out)] == [
        "20261031T120100.000Z-000002"
    ]


def test_prune_refuses_a_negative_keep_and_deletes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--keep -1 would otherwise destroy every raw capture."""
    store = _store(tmp_path)
    assert main(["captures", "prune", "--keep", "-1", "--store", str(store)]) == 1
    assert "--keep must not be negative" in capsys.readouterr().err
    assert main(["captures", "--store", str(store), "--output-format", "json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
