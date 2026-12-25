"""``report.json`` round-trips through its model and obeys its published schema."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from longpole.errors import ReportFormatError, UnknownReferenceError, UsageError
from longpole.model import BuildHeader, PluginStatus, Tree
from longpole.report import (
    REPORT_FILE,
    REPORT_FORMAT_VERSION,
    Report,
    Section,
    read_report,
    section_json,
    write_report,
)
from longpole.store import Store
from tests.support.captures import sample_pass
from tests.support.schemas import report_errors


def sample() -> Report:
    """Two sections and four plugins, two of them failed."""
    return Report(
        header=BuildHeader(
            build="2026-12-17_10-15-00.123",
            key="2026-12-17_10-14-58.0412_a1b2c3",
            tree=Tree(build_dir="/w/b", cmake_version="4.4.4", generator="Ninja"),
            source_dir="/w",
            source_root=None,
            labels=("sha:abc",),
            tool_version="0.1.0",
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
                },
            ),
            "acme.probe": Section(version=3, data="anything"),
        },
        plugins=(
            PluginStatus(id="acme.probe", version="0.1.0", status="ok", elapsed_ms=4),
            PluginStatus(id="clang", version="0.1.0", status="ok", elapsed_ms=2),
            PluginStatus(
                id="acme.slow",
                version="0.1.0",
                status="failed",
                elapsed_ms=1,
                message="boom",
                warnings=("w",),
            ),
            PluginStatus(id="acme.gone", version="0.1.0", status="failed", elapsed_ms=0),
        ),
        warnings=("one warning",),
    )


def document(path: Path) -> Any:
    """The written file as parsed JSON, the way a reader sees it."""
    return json.loads(path.read_text("utf-8"))


def test_a_report_reads_back_as_it_was_written(tmp_path: Path) -> None:
    """Sections, statuses and the run header all survive the file."""
    write_report(tmp_path / REPORT_FILE, sample())
    assert read_report(tmp_path / REPORT_FILE) == sample()


def test_what_is_written_matches_the_schema(tmp_path: Path) -> None:
    """The schema and the serialisation cannot drift apart."""
    write_report(tmp_path / REPORT_FILE, sample())
    assert report_errors(document(tmp_path / REPORT_FILE)) == []


def test_sections_are_written_sorted_so_the_same_findings_give_the_same_bytes(
    tmp_path: Path,
) -> None:
    """Insertion order of the sections does not reach the file."""
    report = sample()
    flipped = replace(report, sections=dict(reversed(report.sections.items())))
    write_report(tmp_path / REPORT_FILE, report)
    first = (tmp_path / REPORT_FILE).read_text("utf-8")
    write_report(tmp_path / REPORT_FILE, flipped)
    # Byte identity is the promise here, so the text is compared as is.
    assert (tmp_path / REPORT_FILE).read_text("utf-8") == first
    assert list(document(tmp_path / REPORT_FILE)["sections"]) == sorted(report.sections)


def test_the_schema_rejects_unknown_keys_and_another_format_version(tmp_path: Path) -> None:
    """The envelope and its header are closed and pinned to version 1; so is a section."""
    write_report(tmp_path / REPORT_FILE, sample())
    data = document(tmp_path / REPORT_FILE)
    assert report_errors({**data, "surprise": 1})
    assert report_errors({**data, "format_version": 2})
    assert report_errors({**data, "header": {**data["header"], "id": "x"}})
    assert report_errors({**data, "header": {**data["header"], "tree": {"build_dir": "/b"}}})
    data["sections"]["core.summary"]["colour"] = "red"
    assert report_errors(data)
    data = document(tmp_path / REPORT_FILE)
    del data["sections"]["acme.probe"]["version"]
    assert report_errors(data)


def test_the_report_of_a_store_without_a_build_fits_the_schema(tmp_path: Path) -> None:
    """No build, no key, no tree: the header says so with nulls, and reads back."""
    header = BuildHeader(
        build=None,
        key=None,
        tree=None,
        source_dir=None,
        source_root=None,
        labels=(),
        tool_version="0.1.0",
    )
    empty = replace(sample(), header=header, sections={}, warnings=("no build recorded",))
    write_report(tmp_path / REPORT_FILE, empty)
    assert report_errors(document(tmp_path / REPORT_FILE)) == []
    assert read_report(tmp_path / REPORT_FILE) == empty


def test_the_schema_leaves_section_data_open(tmp_path: Path) -> None:
    """A section's shape is its writer's business; the envelope only wants a version."""
    write_report(tmp_path / REPORT_FILE, sample())
    data = document(tmp_path / REPORT_FILE)
    data["sections"]["acme.other"] = {"version": 2, "data": [1, {"deep": None}]}
    assert report_errors(data) == []


def test_another_format_version_is_refused(tmp_path: Path) -> None:
    """A reader does not guess at a layout it does not know."""
    write_report(
        tmp_path / REPORT_FILE, replace(sample(), format_version=REPORT_FORMAT_VERSION + 1)
    )
    with pytest.raises(ReportFormatError, match="format version 2, this longpole reads 1"):
        read_report(tmp_path / REPORT_FILE)


def _bad_build(data: dict[str, Any]) -> None:
    data["header"]["build"] = 7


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
        (_bad_build, r"\$\.header\.build"),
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
    write_report(tmp_path / REPORT_FILE, sample())
    data = document(tmp_path / REPORT_FILE)
    damage(data)
    (tmp_path / REPORT_FILE).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ReportFormatError, match=rf"report\.json.*{named}"):
        read_report(tmp_path / REPORT_FILE)


def test_a_file_that_is_not_json_is_named_in_the_error(tmp_path: Path) -> None:
    """Broken JSON is a format error too."""
    (tmp_path / REPORT_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(ReportFormatError, match=r"report\.json.*not JSON"):
        read_report(tmp_path / REPORT_FILE)


def test_a_missing_report_is_not_found(tmp_path: Path) -> None:
    """Missing is not malformed."""
    with pytest.raises(FileNotFoundError):
        read_report(tmp_path / REPORT_FILE)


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


def test_the_store_keeps_a_report_under_the_key_of_its_build(tmp_path: Path) -> None:
    """``<key>/reports/<build>/report.json``; reading resolves a reference to a build."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build")
    build = store.find_build()
    assert build is not None
    written = store.write_report(build, sample())
    assert written == build.key_dir / "reports" / str(build.name) / REPORT_FILE
    assert store.read_report("latest") == sample()
    assert store.read_report(str(build.name)[:16]) == sample()
    assert [path.name for path in written.parent.iterdir()] == [REPORT_FILE]


def test_the_report_of_a_store_without_a_build_lies_outside_every_key(tmp_path: Path) -> None:
    """``reports/no-build/report.json`` at the top; ``latest`` finds it, and keys ignore it."""
    store = Store(tmp_path / "store")
    assert store.find_build() is None
    written = store.write_report(None, sample())
    assert written == tmp_path / "store" / "reports" / "no-build" / REPORT_FILE
    assert store.read_report() == sample()
    assert store.keys() == []


def test_a_build_without_a_report_names_the_command_to_make_one(tmp_path: Path) -> None:
    """The user is told what to run, not shown a missing-file error."""
    store = Store(tmp_path / "store")
    with pytest.raises(UsageError, match=re.escape("run `longpole analyze` first")):
        store.read_report()
    sample_pass(store, tmp_path / "build")
    build = store.find_build()
    assert build is not None
    command = f"run `longpole analyze --build {build.name}` first"
    with pytest.raises(UsageError, match=re.escape(command)):
        store.read_report("latest")
    with pytest.raises(UnknownReferenceError):
        store.read_report("nope")


def test_a_second_report_replaces_the_first(tmp_path: Path) -> None:
    """Analyzing again overwrites; the swap is a rename that leaves no temporary file."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build")
    build = store.find_build()
    first = sample()
    store.write_report(build, first)
    second = replace(first, warnings=("later",))
    path = store.write_report(build, second)
    assert store.read_report() == second
    assert [p.name for p in path.parent.iterdir()] == [REPORT_FILE]
