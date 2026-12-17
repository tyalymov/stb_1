"""``report.json`` round-trips through its model and obeys its published schema."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from longpole.enriched import StageLog
from longpole.errors import ReportFormatError, UnknownReferenceError, UsageError
from longpole.model import PluginStatus
from longpole.report import (
    REPORT_FILE,
    REPORT_FORMAT_VERSION,
    Report,
    Section,
    read_report,
    section_json,
    write_report,
)
from longpole.run import RunHeader
from longpole.store import Store
from tests.support.runs import run_of
from tests.support.schemas import report_errors


def sample() -> Report:
    """Two sections, one analyzer that failed, one that was skipped."""
    return Report(
        run=RunHeader(
            id="20261217T101500.123Z-a1b2c3",
            labels=("sha:abc",),
            tool_version="0.1.0",
            build_dir="/w/b",
            source_dir=None,
            source_root=None,
        ),
        sections={
            "core.summary": Section(
                version=1,
                data={
                    "sessions": [],
                    "phases": [],
                    "slowest_sources": [],
                    "slowest_targets": [],
                    "slowest_custom": [],
                    "hints": [],
                    "ext": {"acme.x": [1, None]},
                },
            ),
            "acme.probe": Section(version=3, data="anything"),
        },
        assemble=StageLog(
            plugins=(PluginStatus(id="core.cmake", version="0.1.0", status="ok", elapsed_ms=3),),
            warnings=("an assemble warning",),
        ),
        enrich=StageLog(
            plugins=(PluginStatus(id="core.actions", version="0.1.0", status="ok", elapsed_ms=4),),
        ),
        plugins=(
            PluginStatus(id="core.summary", version="0.1.0", status="ok", elapsed_ms=2),
            PluginStatus(
                id="core.sizes",
                version="0.1.0",
                status="failed",
                elapsed_ms=1,
                message="boom",
                warnings=("w",),
            ),
            PluginStatus(id="core.tests", version="0.1.0", status="skipped", elapsed_ms=0),
        ),
        warnings=("one warning",),
    )


def document(directory: Path) -> Any:
    """The written file as parsed JSON, the way a reader sees it."""
    return json.loads((directory / REPORT_FILE).read_text("utf-8"))


def test_a_report_reads_back_as_it_was_written(tmp_path: Path) -> None:
    """Sections, statuses and the run header all survive the file."""
    write_report(tmp_path, sample())
    assert read_report(tmp_path) == sample()


def test_what_is_written_matches_the_schema(tmp_path: Path) -> None:
    """The schema and the serialisation cannot drift apart."""
    write_report(tmp_path, sample())
    assert report_errors(document(tmp_path)) == []


def test_sections_are_written_sorted_so_the_same_findings_give_the_same_bytes(
    tmp_path: Path,
) -> None:
    """Insertion order of the sections does not reach the file."""
    report = sample()
    flipped = replace(report, sections=dict(reversed(report.sections.items())))
    write_report(tmp_path, report)
    first = (tmp_path / REPORT_FILE).read_text("utf-8")
    write_report(tmp_path, flipped)
    assert (tmp_path / REPORT_FILE).read_text("utf-8") == first
    assert list(document(tmp_path)["sections"]) == sorted(report.sections)


def test_the_schema_rejects_unknown_keys_and_another_format_version(tmp_path: Path) -> None:
    """The envelope is closed and pinned to version 1; so is a section."""
    write_report(tmp_path, sample())
    data = document(tmp_path)
    assert report_errors({**data, "surprise": 1})
    assert report_errors({**data, "format_version": 2})
    data["sections"]["core.summary"]["colour"] = "red"
    assert report_errors(data)
    data = document(tmp_path)
    del data["sections"]["acme.probe"]["version"]
    assert report_errors(data)


def test_the_schema_leaves_section_data_open(tmp_path: Path) -> None:
    """A section's shape is its analyzer's business; the envelope only wants a version."""
    write_report(tmp_path, sample())
    data = document(tmp_path)
    data["sections"]["acme.other"] = {"version": 2, "data": [1, {"deep": None}]}
    assert report_errors(data) == []


def test_another_format_version_is_refused(tmp_path: Path) -> None:
    """A reader does not guess at a layout it does not know."""
    write_report(tmp_path, replace(sample(), format_version=REPORT_FORMAT_VERSION + 1))
    with pytest.raises(ReportFormatError, match="format version 2"):
        read_report(tmp_path)


def _bad_run_id(data: dict[str, Any]) -> None:
    data["run"]["id"] = 7


def _bad_status(data: dict[str, Any]) -> None:
    data["plugins"][0]["status"] = "great"


def _no_sections(data: dict[str, Any]) -> None:
    del data["sections"]


def _section_without_version(data: dict[str, Any]) -> None:
    del data["sections"]["acme.probe"]["version"]


def _unknown_key(data: dict[str, Any]) -> None:
    data["surprise"] = 1


@pytest.mark.parametrize(
    ("damage", "named"),
    [
        (_bad_run_id, r"\$\.run\.id"),
        (_bad_status, r"\$\.plugins\[0\]\.status"),
        (_no_sections, "'sections'"),
        (_section_without_version, r"\$\.sections\.acme\.probe.*'version'"),
        (_unknown_key, "'surprise'"),
    ],
)
def test_a_malformed_file_is_named_in_the_error(
    tmp_path: Path, damage: Callable[[dict[str, Any]], None], named: str
) -> None:
    """A wrong type, a made-up status or a missing part names the file and where in it."""
    write_report(tmp_path, sample())
    data = document(tmp_path)
    damage(data)
    (tmp_path / REPORT_FILE).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ReportFormatError, match=rf"report\.json.*{named}"):
        read_report(tmp_path)


def test_a_file_that_is_not_json_is_named_in_the_error(tmp_path: Path) -> None:
    """Broken JSON is a format error too."""
    (tmp_path / REPORT_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(ReportFormatError, match=r"report\.json.*not JSON"):
        read_report(tmp_path)


def test_a_directory_without_a_report_is_not_found(tmp_path: Path) -> None:
    """Missing is not malformed."""
    with pytest.raises(FileNotFoundError):
        read_report(tmp_path)


@dataclass(frozen=True, kw_only=True)
class _Row:
    name: str
    sizes: tuple[int, ...]


def test_section_data_becomes_plain_json() -> None:
    """A dataclass turns into its fields and a tuple into a list."""
    assert section_json(_Row(name="a", sizes=(1, 2))) == {"name": "a", "sizes": [1, 2]}
    assert section_json({"rows": (_Row(name="b", sizes=()),)}) == {
        "rows": [{"name": "b", "sizes": []}]
    }
    assert section_json(None) is None


@pytest.mark.parametrize("bad", [{"x": {1, 2}}, {"x": object()}, float("nan")])
def test_data_that_json_cannot_carry_is_refused_where_it_is_made(bad: object) -> None:
    """Sets, arbitrary objects and ``nan`` fail at once, not when the report is written."""
    with pytest.raises((TypeError, ValueError)):
        section_json(bad)


def test_the_store_keeps_a_report_next_to_its_run(tmp_path: Path) -> None:
    """Writing needs the run to exist; reading resolves references like any run command."""
    store = Store(tmp_path)
    run = run_of()
    store.write_run(run)
    report = replace(sample(), run=run.run)
    written = store.write_report(run.run.id, report)
    assert written == tmp_path / "runs" / run.run.id / REPORT_FILE
    assert store.read_report("latest") == report
    assert {path.name for path in (tmp_path / "runs").iterdir()} == {run.run.id}
    with pytest.raises(FileNotFoundError):
        store.write_report("20200101T000000.000Z-000000", report)


def test_a_run_without_a_report_names_the_command_to_make_one(tmp_path: Path) -> None:
    """The user is told what to run, not shown a missing-file error."""
    store = Store(tmp_path)
    run = run_of()
    store.write_run(run)
    with pytest.raises(UsageError, match=r"longpole analyze " + run.run.id):
        store.read_report("latest")
    with pytest.raises(UnknownReferenceError):
        store.read_report("nope")


def test_a_second_report_replaces_the_first(tmp_path: Path) -> None:
    """Analyzing again overwrites; the swap is a rename."""
    store = Store(tmp_path)
    run = run_of()
    store.write_run(run)
    first = replace(sample(), run=run.run)
    store.write_report(run.run.id, first)
    second = replace(first, warnings=("later",))
    store.write_report(run.run.id, second)
    assert store.read_report(run.run.id) == second
