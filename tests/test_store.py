"""Runs round-trip through the dump format, and the store finds them again by reference."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from longpole import dump
from longpole.cmake import fileapi, snippets
from longpole.env import collect
from longpole.errors import DumpFormatError, SnippetFormatError, UnknownReferenceError
from longpole.model import Capture, DataVersion, Manifest
from longpole.store import CaptureSummary, Store, new_capture_id
from tests.conftest import BuiltChain
from tests.support.captures import raw_files, sample_capture, write_capture


def _dump(run: Capture, tmp_path: Path) -> Path:
    """Write a run's dump under ``tmp_path/run`` from synthesised raw files."""
    files = raw_files(run, tmp_path / "raw")
    directory = tmp_path / "run"
    dump.write_dump(
        directory,
        run.manifest,
        index=files.index,
        snippets=files.snippets,
        reply_dir=files.reply_dir,
    )
    return directory


def test_dump_round_trip_preserves_every_field(tmp_path: Path) -> None:
    """Raw files written for a run read back as an equal run, optional parts included."""
    run = sample_capture()
    assert dump.read_capture(_dump(run, tmp_path)) == run


def test_dump_layout_matches_the_documented_format(tmp_path: Path) -> None:
    """The files docs/dump-format.md lists are there: a manifest and CMake's own files."""
    run = sample_capture(labels=("ci:42",))
    directory = _dump(run, tmp_path)

    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format_version"] == 3
    assert manifest["labels"] == ["ci:42"]
    assert manifest["environment"]["generator"] == "Ninja"
    assert sorted(path.name for path in directory.iterdir()) == ["manifest.json", "raw"]
    assert (directory / "raw" / "index.json").is_file()
    assert len(list((directory / "raw" / "snippets").iterdir())) == len(run.steps)
    assert (directory / "raw" / "fileapi" / "codemodel-v2.json").is_file()


def test_a_run_without_a_reply_has_no_graph_unless_lent_one(tmp_path: Path) -> None:
    """Without raw/fileapi the run reads back graphless; a reply directory passed in fills it."""
    run = sample_capture(with_graph=False, with_system=False)
    directory = _dump(run, tmp_path)
    assert not (directory / "raw" / "fileapi").exists()
    assert dump.read_capture(directory) == run

    lender = raw_files(sample_capture(), tmp_path / "lender")
    assert lender.reply_dir is not None
    borrowed = dump.read_capture(directory, reply_from=lender.reply_dir)
    assert borrowed.graph == sample_capture().graph
    assert borrowed.toolchains == sample_capture().toolchains


def test_unknown_snippet_fields_survive_a_read(tmp_path: Path) -> None:
    """A field this longpole does not know lands in Step.extra instead of failing the read."""
    run = sample_capture()
    loaded = dump.read_capture(_dump(run, tmp_path))
    assert [step.extra for step in loaded.steps if step.extra] == [{"futureField": 2}]


def test_broken_snippet_is_a_format_error_naming_the_file(tmp_path: Path) -> None:
    """A corrupted snippet is reported by name; the dump stays on disk for a fix."""
    directory = _dump(sample_capture(), tmp_path)
    victim = sorted((directory / "raw" / "snippets").iterdir())[1]
    victim.write_text("{broken", encoding="utf-8")
    with pytest.raises(SnippetFormatError, match=victim.name):
        dump.read_capture(directory)


def test_broken_manifest_is_a_dump_format_error(tmp_path: Path) -> None:
    """A manifest with a wrong field type is reported as a dump problem with the location."""
    directory = _dump(sample_capture(), tmp_path)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    manifest["hook"] = 7
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DumpFormatError, match="hook"):
        dump.read_capture(directory)


def test_run_ids_sort_by_time() -> None:
    """Ids embed the capture time, so lexical order is capture order."""
    earlier = new_capture_id(datetime(2026, 10, 31, 12, 0, 0, 100_000, tzinfo=UTC))
    later = new_capture_id(datetime(2026, 10, 31, 12, 0, 0, 900_000, tzinfo=UTC))
    assert earlier.startswith("20261031T120000.100Z-")
    assert len(earlier) == len("20261031T120000.100Z-") + 6
    assert earlier < later, "milliseconds order two runs of the same second"


def _three_captures(store: Store) -> list[Capture]:
    """Store three runs with distinct ids, commits and labels."""
    runs = [
        sample_capture(
            capture_id="20261031T120000Z-000001",
            created_at="2026-10-31T12:00:00+00:00",
            labels=("first",),
        ),
        sample_capture(
            capture_id="20261031T120100Z-000002",
            created_at="2026-10-31T12:01:00+00:00",
            labels=("ci:7",),
            build_dir="/elsewhere/build",
        ),
        sample_capture(
            capture_id="20261031T120200Z-000003",
            created_at="2026-10-31T12:02:00+00:00",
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
    assert [s.capture_id for s in store.summaries()] == [r.manifest.capture_id for r in runs]
    first = CaptureSummary.read(store.captures_dir / runs[0].manifest.capture_id)
    assert store.summaries()[0] == first
    assert first.step_count == len(runs[0].steps)
    assert store.latest() == runs[2]
    assert [path.name for path in (tmp_path / "store").iterdir()] == ["captures"]


def test_references_resolve_to_the_right_run(tmp_path: Path) -> None:
    """latest, latest~N, id prefixes and label: all find their run; a path is itself."""
    store = Store(tmp_path / "store")
    first, second, third = _three_captures(store)
    assert store.read("latest") == third
    assert store.read("latest~1") == second
    assert store.read("latest~2") == first
    assert store.read("20261031T120000Z") == first
    assert store.read("label:ci:7") == second
    assert store.read(str(store.captures_dir / second.manifest.capture_id)) == second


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
    assert store.latest() is None
    assert store.summaries() == []
    with pytest.raises(UnknownReferenceError):
        store.resolve("latest")


def test_list_filters_by_build_dir_and_label(tmp_path: Path) -> None:
    """Filters narrow the listing without changing its order."""
    store = Store(tmp_path / "store")
    first, second, third = _three_captures(store)
    assert [s.capture_id for s in store.list(build_dir=Path("/work/project/build"))] == [
        first.manifest.capture_id,
        third.manifest.capture_id,
    ]
    assert [s.capture_id for s in store.list(label="ci:7")] == [second.manifest.capture_id]
    since = datetime(2026, 10, 31, 12, 1, 0, tzinfo=UTC)
    assert [s.capture_id for s in store.list(since=since)] == [
        second.manifest.capture_id,
        third.manifest.capture_id,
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
    assert removed == [first.manifest.capture_id, second.manifest.capture_id]
    assert [s.capture_id for s in store.summaries()] == [third.manifest.capture_id]
    assert not (store.captures_dir / first.manifest.capture_id).exists()
    assert store.read("latest") == third


def test_prune_by_age_uses_the_capture_time(tmp_path: Path) -> None:
    """Runs captured before the window go; a run from last year is gone, today's stays."""
    store = Store(tmp_path / "store")
    old = sample_capture(
        capture_id="20250101T000000Z-000001", created_at="2025-01-01T00:00:00+00:00"
    )
    recent = sample_capture(
        capture_id="20991231T000000Z-000002", created_at=datetime.now(UTC).isoformat()
    )
    write_capture(store, old)
    write_capture(store, recent)
    assert store.prune(older_than=timedelta(days=30)) == [old.manifest.capture_id]
    assert store.read("latest") == recent

    assert store.prune(older_than=timedelta(seconds=-1)) == [recent.manifest.capture_id]
    assert store.latest() is None


@pytest.mark.cmake
@pytest.mark.slow
def test_a_real_capture_round_trips_through_the_store(
    built_chain: BuiltChain, tmp_path: Path
) -> None:
    """What the callback copies from a real build reads back as a complete run."""
    capture = built_chain.build_capture
    index = snippets.read_index(
        capture.directory / "index.json", data_dir=capture.directory / "snippets"
    )
    manifest = Manifest(
        capture_id=new_capture_id(datetime.now(UTC)),
        created_at=datetime.now(UTC).isoformat(),
        tool_version="test",
        hook=index.hook,
        build_dir=str(index.build_dir),
        environment=collect(built_chain.project.build_dir),
        labels=("test",),
    )
    store = Store(tmp_path / "store")
    store.write(
        manifest,
        index=index.path,
        snippets=index.snippet_paths,
        reply_dir=fileapi.reply_dir(built_chain.project.build_dir),
    )

    loaded = store.read("latest")
    assert loaded.manifest == manifest
    assert loaded.steps == snippets.read_steps(index)
    assert loaded.graph is not None
    assert sorted(target.name for target in loaded.graph.targets) == ["a", "b", "c"]
    assert [toolchain.language for toolchain in loaded.toolchains] == ["C"]
    assert loaded.system == index.system
    assert loaded.data_version == DataVersion(
        major=1, minor={3: 0, 4: 1, 5: 2}[built_chain.version[1]]
    )
    dump_dir = store.captures_dir / manifest.capture_id
    assert len(list((dump_dir / "raw" / "snippets").iterdir())) == len(loaded.steps)
    assert (dump_dir / "raw" / "fileapi").is_dir()


def test_a_build_borrows_the_graph_from_the_configure_before_it(tmp_path: Path) -> None:
    """A run without a reply gets the newest earlier reply of its tree, and only its tree."""
    store = Store(tmp_path / "store")
    configure = sample_capture(
        capture_id="20261031T120000Z-000001", created_at="2026-10-31T12:00:00+00:00"
    )
    build = sample_capture(
        capture_id="20261031T120100Z-000002",
        created_at="2026-10-31T12:01:00+00:00",
        with_graph=False,
    )
    elsewhere = sample_capture(
        capture_id="20261031T120200Z-000003",
        created_at="2026-10-31T12:02:00+00:00",
        build_dir="/elsewhere/build",
        with_graph=False,
    )
    earlier_build = sample_capture(
        capture_id="20261031T115900Z-000000",
        created_at="2026-10-31T11:59:00+00:00",
        with_graph=False,
    )
    for run in (earlier_build, configure, build, elsewhere):
        write_capture(store, run)

    assert store.read(build.manifest.capture_id).graph == configure.graph
    assert store.read(build.manifest.capture_id).toolchains == configure.toolchains
    assert store.read(elsewhere.manifest.capture_id).graph is None, "another tree"
    assert store.read(earlier_build.manifest.capture_id).graph is None, "before any configure"


def test_runs_captured_within_one_second_keep_capture_order(tmp_path: Path) -> None:
    """A build and the ctest run after it share a second; the milliseconds in the id order them."""
    store = Store(tmp_path)
    later = sample_capture(
        capture_id="20261031T120000.900Z-aaaaaa", created_at="2026-10-31T12:00:00.900+00:00"
    )
    earlier = sample_capture(
        capture_id="20261031T120000.100Z-zzzzzz", created_at="2026-10-31T12:00:00.100+00:00"
    )
    write_capture(store, later)
    write_capture(store, earlier)
    assert [summary.capture_id for summary in store.summaries()] == [
        "20261031T120000.100Z-zzzzzz",
        "20261031T120000.900Z-aaaaaa",
    ]
    assert store.resolve("latest") == store.captures_dir / "20261031T120000.900Z-aaaaaa"
    assert store.resolve("latest~1") == store.captures_dir / "20261031T120000.100Z-zzzzzz"
