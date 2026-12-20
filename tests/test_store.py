"""Runs round-trip through the dump format, and the store finds them again by reference."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from longpole import capture, dump
from longpole.cmake import fileapi, snippets
from longpole.errors import (
    DumpFormatError,
    UnknownReferenceError,
)
from longpole.model import DataVersion, Environment, Manifest, new_capture_id
from longpole.run import Run, RunHeader, TargetGraph
from longpole.store import (
    CaptureSummary,
    Store,
    configure_key,
    key_time,
    operation_name,
    operation_time,
)
from tests.conftest import BuiltChain
from tests.support.captures import (
    CaptureSpec,
    sample_capture,
    write_capture,
    write_dump,
)


def _dump(run: CaptureSpec, tmp_path: Path) -> Path:
    """Write a capture's dump under ``tmp_path/<capture_id>`` from synthesised raw files."""
    return write_dump(tmp_path / run.capture_id, run)


def test_a_dump_reads_back_its_manifest_and_index(tmp_path: Path) -> None:
    """Raw files written for a capture read back as its manifest and its index."""
    run = sample_capture()
    directory = _dump(run, tmp_path)
    assert dump.read_manifest(directory) == run.manifest
    index = dump.read_index(directory)
    assert index.version == run.data_version
    assert len(index.snippet_paths) == len(run.steps)
    assert all(path.is_file() for path in index.snippet_paths)


def test_dump_layout_matches_the_documented_format(tmp_path: Path) -> None:
    """The files docs/dump-format.md lists are there: a manifest and CMake's own files."""
    run = sample_capture(labels=("ci:42",))
    directory = _dump(run, tmp_path)

    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format_version"] == 5
    assert manifest["labels"] == ["ci:42"]
    assert manifest["environment"]["generator"] == "Ninja"
    assert sorted(path.name for path in directory.iterdir()) == ["manifest.json", "raw"]
    raw = directory / "raw" / "core.cmake"
    assert (raw / "index.json").is_file()
    assert len(list((raw / "data").iterdir())) == len(run.steps)
    assert (raw / "fileapi" / "codemodel-v2.json").is_file()


def test_a_capture_without_a_reply_has_no_fileapi_directory(tmp_path: Path) -> None:
    """Only a configure copies the File API reply into its dump."""
    directory = _dump(sample_capture(with_graph=False, with_system=False), tmp_path)
    assert not (directory / "raw" / "core.cmake" / "fileapi").exists()
    assert not dump.reply_dir(directory).is_dir()


def test_format_4_capture_is_refused(tmp_path: Path) -> None:
    """A capture of the older layout says so instead of failing on a missing field."""
    directory = _dump(sample_capture(), tmp_path)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    manifest["format_version"] = 4
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DumpFormatError, match="is format 4; this longpole reads format 5"):
        dump.read_manifest(directory)


def test_warnings_survive_the_manifest(tmp_path: Path) -> None:
    """What the copy could not store reads back as written."""
    run = sample_capture()
    manifest = dump.read_manifest(_dump(run, tmp_path))
    assert manifest.warnings == ("tests not listed: no ctest",)


def test_a_capture_with_an_unreadable_index_is_a_problem_not_a_crash(tmp_path: Path) -> None:
    """One capture's index is gone: it lists with the reason, and the others still list."""
    store = Store(tmp_path / "store")
    broken = write_capture(store, sample_capture(capture_id="20261031T120000.000Z-bad001"))
    write_capture(store, sample_capture(capture_id="20261031T120001.000Z-good01"))
    (broken / "raw" / "core.cmake" / "index.json").unlink()
    bad, good = store.summaries()
    assert bad.problem is not None
    assert "index or snippets unreadable" in bad.problem
    assert bad.step_count == 0
    assert good.problem is None
    assert good.step_count > 0


def test_a_fill_that_raises_leaves_no_staging_directory(tmp_path: Path) -> None:
    """A crash while filling is passed on, and nothing half-written stays under captures/."""
    store = Store(tmp_path / "store")

    def fill(directory: Path) -> Manifest:
        (directory / "raw").mkdir()
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        store.write("20261031T120000.000Z-abc123", fill)
    assert list(store.captures_dir.iterdir()) == []


def test_broken_manifest_is_a_dump_format_error(tmp_path: Path) -> None:
    """A manifest with a wrong field type is reported as a dump problem with the location."""
    directory = _dump(sample_capture(), tmp_path)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    manifest["hook"] = 7
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DumpFormatError, match="hook"):
        dump.read_manifest(directory)


def test_run_ids_sort_by_time() -> None:
    """Ids embed the capture time, so lexical order is capture order."""
    earlier = new_capture_id(datetime(2026, 10, 31, 12, 0, 0, 100_000, tzinfo=UTC))
    later = new_capture_id(datetime(2026, 10, 31, 12, 0, 0, 900_000, tzinfo=UTC))
    assert earlier.startswith("20261031T120000.100Z-")
    assert len(earlier) == len("20261031T120000.100Z-") + 6
    assert earlier < later, "milliseconds order two runs of the same second"


def _three_captures(store: Store) -> list[CaptureSpec]:
    """Store three runs with distinct ids, commits and labels."""
    runs = [
        sample_capture(
            capture_id="20261031T120000.000Z-000001",
            labels=("first",),
        ),
        sample_capture(
            capture_id="20261031T120100.000Z-000002",
            labels=("ci:7",),
            build_dir="/elsewhere/build",
        ),
        sample_capture(
            capture_id="20261031T120200.000Z-000003",
            labels=(),
        ),
    ]
    for run in runs:
        write_capture(store, run)
    return runs


def test_store_lists_oldest_first_and_the_last_name_is_the_latest(tmp_path: Path) -> None:
    """Summaries come out in name order, which is capture order; the store holds runs only."""
    store = Store(tmp_path / "store")
    runs = _three_captures(store)
    assert [s.capture_id for s in store.summaries()] == [r.capture_id for r in runs]
    first = CaptureSummary.read(store.captures_dir / runs[0].capture_id)
    assert store.summaries()[0] == first
    assert first.step_count == len(runs[0].steps)
    assert store.resolve("latest") == store.captures_dir / runs[2].capture_id
    assert [path.name for path in (tmp_path / "store").iterdir()] == ["captures"]


def test_references_resolve_to_the_right_run(tmp_path: Path) -> None:
    """latest, latest~N, id prefixes and label: all find their run; a path is itself."""
    store = Store(tmp_path / "store")
    first, second, third = _three_captures(store)
    directory = store.captures_dir
    assert store.resolve("latest") == directory / third.capture_id
    assert store.resolve("latest~1") == directory / second.capture_id
    assert store.resolve("latest~2") == directory / first.capture_id
    assert store.resolve("20261031T120000") == directory / first.capture_id
    assert store.resolve("label:ci:7") == directory / second.capture_id
    assert store.resolve(str(directory / second.capture_id)) == directory / second.capture_id


def test_unresolvable_references_say_why(tmp_path: Path) -> None:
    """Nothing found, too far back, and an ambiguous prefix are distinct messages."""
    store = Store(tmp_path / "store")
    _three_captures(store)
    with pytest.raises(UnknownReferenceError, match="no capture matches"):
        store.resolve("zzz")
    with pytest.raises(UnknownReferenceError, match="only 3"):
        store.resolve("latest~3")
    with pytest.raises(UnknownReferenceError, match="ambiguous"):
        store.resolve("20261031T12")
    with pytest.raises(UnknownReferenceError, match="labelled"):
        store.resolve("label:nope")


def test_empty_store_has_no_latest(tmp_path: Path) -> None:
    """A store that was never written to is empty, not broken."""
    store = Store(tmp_path / "store")
    assert store.summaries() == []
    with pytest.raises(UnknownReferenceError):
        store.resolve("latest")


def test_list_filters_by_build_dir_and_label(tmp_path: Path) -> None:
    """Filters narrow the listing without changing its order."""
    store = Store(tmp_path / "store")
    first, second, third = _three_captures(store)
    assert [s.capture_id for s in store.list(build_dir=Path("/work/project/build"))] == [
        first.capture_id,
        third.capture_id,
    ]
    assert [s.capture_id for s in store.list(label="ci:7")] == [second.capture_id]
    since = datetime(2026, 10, 31, 12, 1, 0, tzinfo=UTC)
    assert [s.capture_id for s in store.list(since=since)] == [
        second.capture_id,
        third.capture_id,
    ]


def test_writing_the_same_id_twice_is_refused(tmp_path: Path) -> None:
    """Run ids are unique; a second write with the same id is an error, not an overwrite."""
    store = Store(tmp_path / "store")
    write_capture(store, sample_capture())
    with pytest.raises(FileExistsError):
        write_capture(store, sample_capture())


def test_prune_keeps_the_newest_and_fixes_latest(tmp_path: Path) -> None:
    """Pruning by count removes the oldest runs and leaves the index consistent."""
    store = Store(tmp_path / "store")
    first, second, third = _three_captures(store)
    removed = store.prune(keep=1)
    assert removed == [first.capture_id, second.capture_id]
    assert [s.capture_id for s in store.summaries()] == [third.capture_id]
    assert not (store.captures_dir / first.capture_id).exists()
    assert store.resolve("latest") == store.captures_dir / third.capture_id


def test_prune_by_age_uses_the_capture_time(tmp_path: Path) -> None:
    """Runs captured before the window go; a run from last year is gone, today's stays."""
    store = Store(tmp_path / "store")
    old = sample_capture(capture_id="20250101T000000.000Z-000001")
    recent = sample_capture(capture_id=new_capture_id(datetime.now(UTC)))
    write_capture(store, old)
    write_capture(store, recent)
    assert store.prune(older_than=timedelta(days=30)) == [old.capture_id]
    assert store.resolve("latest") == store.captures_dir / recent.capture_id

    assert store.prune(older_than=timedelta(seconds=-60)) == [recent.capture_id]
    assert store.summaries() == []


def _copy_real_capture(
    directory: Path, index: snippets.Index, built_chain: BuiltChain, manifest: Manifest
) -> Manifest:
    """What the callback does with a real index: copy it, its snippets and the reply."""
    capture.copy_index(
        index.path,
        index.path.parent / "snippets",
        capture.raw_dir(directory),
        snippets=tuple(path.name for path in index.snippet_paths),
    )
    capture.copy_reply(fileapi.reply_dir(built_chain.project.build_dir), capture.raw_dir(directory))
    return manifest


@pytest.mark.cmake
@pytest.mark.slow
def test_a_real_capture_round_trips_through_the_store(
    built_chain: BuiltChain, tmp_path: Path
) -> None:
    """What the callback copies from a real build lists with its steps and reads back as copied."""
    recorded = built_chain.build_capture
    index = snippets.read_index(
        recorded.directory / "index.json", data_dir=recorded.directory / "snippets"
    )
    capture_id = new_capture_id(datetime.now(UTC))
    manifest = Manifest(
        tool_version="test",
        hook=index.hook,
        build_dir=str(index.build_dir),
        environment=Environment(
            cmake_version=".".join(map(str, built_chain.version)), generator="Ninja"
        ),
        labels=("test",),
    )
    store = Store(tmp_path / "store")
    store.write(
        capture_id,
        lambda directory: _copy_real_capture(directory, index, built_chain, manifest),
    )

    directory = store.resolve("latest")
    assert directory.name == capture_id
    assert dump.read_manifest(directory) == manifest
    (summary,) = store.summaries()
    assert summary.problem is None
    assert summary.step_count == len(index.snippet_paths)
    copied = dump.read_index(directory)
    assert copied.system == index.system
    assert copied.version == DataVersion(major=1, minor={3: 0, 4: 1, 5: 2}[built_chain.version[1]])
    raw = directory / "raw" / "core.cmake"
    assert len(list((raw / "data").iterdir())) == summary.step_count
    assert (raw / "fileapi").is_dir()


def test_runs_captured_within_one_second_keep_capture_order(tmp_path: Path) -> None:
    """A build and the ctest run after it share a second; the milliseconds in the id order them."""
    store = Store(tmp_path)
    later = sample_capture(capture_id="20261031T120000.900Z-aaaaaa")
    earlier = sample_capture(capture_id="20261031T120000.100Z-zzzzzz")
    write_capture(store, later)
    write_capture(store, earlier)
    assert [summary.capture_id for summary in store.summaries()] == [
        "20261031T120000.100Z-zzzzzz",
        "20261031T120000.900Z-aaaaaa",
    ]
    assert store.resolve("latest") == store.captures_dir / "20261031T120000.900Z-aaaaaa"
    assert store.resolve("latest~1") == store.captures_dir / "20261031T120000.100Z-zzzzzz"


def _run(run_id: str, *, labels: tuple[str, ...] = (), build_dir: str | None = "/b") -> Run:
    """An empty run with the given identity."""
    return Run(
        run=RunHeader(
            id=run_id,
            labels=labels,
            tool_version="test",
            build_dir=build_dir,
            source_dir=None,
            source_root=None,
        ),
        sessions=(),
        targets=TargetGraph(),
        commands=(),
        tests=(),
        attachments=(),
        ext={},
        plugins=(),
        warnings=(),
    )


def _three_runs(store: Store) -> list[Run]:
    """Store three runs with distinct ids and labels."""
    runs = [
        _run("20261031T120000.000Z-000001", labels=("first",)),
        _run("20261031T120100.000Z-000002", labels=("ci:7",), build_dir="/elsewhere"),
        _run("20261031T120200.000Z-000003", build_dir=None),
    ]
    for run in runs:
        store.write_run(run)
    return runs


def test_run_references_resolve_like_capture_references(tmp_path: Path) -> None:
    """latest, latest~N, id prefixes, label: and a path all find their run."""
    store = Store(tmp_path / "store")
    first, second, third = _three_runs(store)
    assert store.read_run("latest") == third
    assert store.read_run("latest~1") == second
    assert store.read_run("latest~2") == first
    assert store.read_run("20261031T120000") == first
    assert store.read_run("label:ci:7") == second
    assert store.read_run(str(store.runs_dir / second.run.id)) == second


def test_unresolvable_run_references_say_why(tmp_path: Path) -> None:
    """Nothing found, too far back, no such label and an ambiguous prefix are distinct."""
    store = Store(tmp_path / "store")
    _three_runs(store)
    with pytest.raises(UnknownReferenceError, match="no run matches"):
        store.resolve_run("zzz")
    with pytest.raises(UnknownReferenceError, match="only 3 run"):
        store.resolve_run("latest~3")
    with pytest.raises(UnknownReferenceError, match="no run labelled 'nope'"):
        store.resolve_run("label:nope")
    with pytest.raises(UnknownReferenceError, match="ambiguous"):
        store.resolve_run("20261031T12")
    with pytest.raises(UnknownReferenceError, match="only 0 run"):
        Store(tmp_path / "empty").resolve_run("latest")


def test_run_summaries_come_from_the_header_oldest_first(tmp_path: Path) -> None:
    """The listing needs id, labels and build dir, and nothing from the staging leftovers."""
    store = Store(tmp_path / "store")
    runs = _three_runs(store)
    (store.runs_dir / ".tmp-leftover").mkdir()
    assert [(s.run_id, s.labels, s.build_dir) for s in store.run_summaries()] == [
        (run.run.id, run.run.labels, run.run.build_dir) for run in runs
    ]
    assert Store(tmp_path / "empty").run_summaries() == []


def test_runs_and_captures_live_side_by_side(tmp_path: Path) -> None:
    """A run in the store does not show up as a capture, and the other way round."""
    store = Store(tmp_path / "store")
    _three_captures(store)
    _three_runs(store)
    assert len(store.summaries()) == 3
    assert len(store.run_summaries()) == 3
    assert sorted(path.name for path in (tmp_path / "store").iterdir()) == ["captures", "runs"]


def test_a_failed_run_write_leaves_nothing_and_a_repeat_is_refused(tmp_path: Path) -> None:
    """The run appears whole or not at all; an id is written once."""
    store = Store(tmp_path / "store")
    bad = replace(_run("20261031T120000.000Z-000001"), ext={"x": object()})
    with pytest.raises(TypeError):
        store.write_run(bad)
    assert list(store.runs_dir.iterdir()) == []
    good = _run("20261031T120000.000Z-000001")
    store.write_run(good)
    with pytest.raises(FileExistsError, match=r"run 20261031T120000\.000Z-000001 already exists"):
        store.write_run(good)


def test_a_broken_run_file_is_summarised_with_a_problem(tmp_path: Path) -> None:
    """Listing marks the broken run and still reads the others."""
    store = Store(tmp_path / "store")
    _three_runs(store)
    broken = "20261031T120100.000Z-000002"
    (store.runs_dir / broken / "run.json").write_text("{", encoding="utf-8")
    summaries = store.run_summaries()
    assert [s.problem is None for s in summaries] == [True, False, True]
    assert "not JSON" in (summaries[1].problem or "")
    assert summaries[1].run_id == broken


def test_id_prefix_and_latest_references_do_not_read_run_files(tmp_path: Path) -> None:
    """A broken run elsewhere blocks no reference; label: just does not find it."""
    store = Store(tmp_path / "store")
    runs = _three_runs(store)
    (store.runs_dir / runs[0].run.id / "run.json").write_text("{", encoding="utf-8")
    assert store.resolve_run("latest").name == runs[2].run.id
    assert store.resolve_run("latest~1").name == runs[1].run.id
    assert store.resolve_run(runs[1].run.id[:20]).name == runs[1].run.id
    with pytest.raises(UnknownReferenceError, match="no run labelled"):
        store.resolve_run("label:anything")


def test_prune_refuses_a_negative_keep(tmp_path: Path) -> None:
    """The store guards the count itself, whoever calls it."""
    store = Store(tmp_path / "store")
    with pytest.raises(ValueError, match="keep must not be negative"):
        store.prune_runs(keep=-1)
    with pytest.raises(ValueError, match="keep must not be negative"):
        store.prune(keep=-1)


def test_a_configure_key_is_cmakes_utc_time_and_a_hash_of_the_build_dir() -> None:
    """The time is copied digit for digit; the suffix tells two trees apart."""
    content = "content/cmake-2026-12-20T19-46-44-0911.json"
    assert configure_key(content, Path("/work/build")) == "2026-12-20_19-46-44.0911_943988"
    assert configure_key(content, Path("/work/other")) == "2026-12-20_19-46-44.0911_b243c0"


@pytest.mark.parametrize(
    "content",
    [
        "cmake-2026-12-20T19-46-44-0911.json",
        "content/cmake-2026-12-20T19-46-44-911.json",
        "content/cmake-2026-12-20T19-46-44-0911.json.bak",
        "/data/content/cmake-2026-12-20T19-46-44-0911.json",
        "content/index-2026-12-20T19-46-44-0911.json",
    ],
)
def test_a_configure_key_needs_the_name_of_a_content_file(content: str) -> None:
    """Anything else in ``cmakeContent`` names no configure."""
    with pytest.raises(ValueError, match="not the name of a CMake content file"):
        configure_key(content, Path("/work/build"))


def test_an_operation_is_named_by_its_utc_start_to_the_millisecond() -> None:
    """Milliseconds keep three digits, leading zeros included."""
    assert operation_name(1797796005103) == "2026-12-20_19-46-45.103"
    assert operation_name(1797814923007) == "2026-12-21_01-02-03.007"


def test_an_operation_name_does_not_depend_on_the_local_time_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In Los Angeles the local date is a day earlier; the name stays UTC."""
    start_ms = 1797814923007
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        assert time.localtime(start_ms // 1000).tm_mday == 20  # the zone took effect
        assert operation_name(start_ms) == "2026-12-21_01-02-03.007"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_names_read_back_as_utc_moments() -> None:
    """An operation name gives back its start; a key gives back the content file's time."""
    start_ms = 1797796005103
    started = datetime(2026, 12, 20, 19, 46, 45, 103000, tzinfo=UTC)
    assert operation_time(operation_name(start_ms)) == started
    assert operation_time("2026-12-20_19-46-45.103-2") == started
    assert key_time("2026-12-20_19-46-45.0103_943988") == started


def test_keys_and_operations_order_by_time_not_by_name() -> None:
    """A key's four digits are milliseconds: ``.0950`` is later than ``.100``."""
    key = "2026-12-20_19-46-44.0950_943988"
    operation = "2026-12-20_19-46-44.100"
    assert key.split("_")[1] < operation.split("_")[1]
    assert key_time(key) > operation_time(operation)
    assert key_time("2026-12-20_19-46-44.0911_943988") == operation_time("2026-12-20_19-46-44.911")


@pytest.mark.parametrize(
    "name",
    ["latest", "2026-12-20_19-46-44.911", "2026-12-20_19-46-44.0911_94398", "20261220T194644"],
)
def test_key_time_refuses_what_is_not_a_key(name: str) -> None:
    """Run ids, operation names and short hashes are not keys."""
    with pytest.raises(ValueError, match="not a configure key"):
        key_time(name)


@pytest.mark.parametrize(
    "name",
    [
        "latest",
        "2026-12-20_19-46-44.0911_943988",
        "2026-12-20_19-46-44.91",
        "2026-12-20_19-46-44.911-",
    ],
)
def test_operation_time_refuses_what_is_not_an_operation_name(name: str) -> None:
    """Keys, short milliseconds and a dangling dash are not operation names."""
    with pytest.raises(ValueError, match="not an operation name"):
        operation_time(name)
