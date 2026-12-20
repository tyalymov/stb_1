"""The store keeps operations by configure key and runs, and finds them again by reference."""

from __future__ import annotations

import json
import os
import stat
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from longpole.errors import StoreFormatError, UnknownReferenceError
from longpole.model import Manifest, Tree
from longpole.run import Run, RunHeader, TargetGraph
from longpole.store import (
    Operation,
    OperationKind,
    Store,
    configure_key,
    key_time,
    operation_name,
    operation_time,
)

CONTENT_A = "content/cmake-2026-12-01T00-00-00-0000.json"
CONTENT_B = "content/cmake-2026-12-01T01-00-00-0000.json"
KEY_A = configure_key(CONTENT_A, Path("/a/build"))
KEY_B = configure_key(CONTENT_B, Path("/b/build"))
START = 1_796_083_201_000
"""One second after the configure of :data:`KEY_A`."""


def _write(
    store: Store,
    key: str,
    kind: OperationKind,
    start_ms: int,
    *,
    labels: tuple[str, ...] = (),
    show_only: bool = False,
) -> Operation:
    """Store an operation of one snippet the way the callback does."""

    def fill(staging: Path) -> Manifest:
        snippet = {"role": kind, "timeStart": start_ms, "duration": 1}
        if show_only:
            snippet["showOnly"] = True
        (staging / f"{kind}-1.json").write_text(json.dumps(snippet), encoding="utf-8")
        return Manifest(tool_version="test", hook="manual", labels=labels)

    name = None if kind == "configure" else operation_name(start_ms)
    return store.write_operation(key, kind, name, fill)


def test_an_operation_is_written_whole_with_its_manifest_last(tmp_path: Path) -> None:
    """The folder holds the snippets and the manifest; nothing of the staging stays."""
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START, labels=("ci",))
    assert build.id == f"{KEY_A}/build/{operation_name(START)}"
    assert build.path == store.root / KEY_A / "build" / operation_name(START)
    assert sorted(path.name for path in build.path.iterdir()) == ["build-1.json", "manifest.json"]
    assert [path.name for path in build.snippet_paths()] == ["build-1.json"]
    assert store.manifest(build) == Manifest(tool_version="test", hook="manual", labels=("ci",))
    assert sorted(path.name for path in (store.root / KEY_A).iterdir()) == ["build"]


def test_a_fill_that_raises_leaves_nothing(tmp_path: Path) -> None:
    """A crash while filling is passed on, and neither the folder nor the staging stays."""
    store = Store(tmp_path / "store")

    def fill(staging: Path) -> Manifest:
        (staging / "build-1.json").write_text("{}")
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        store.write_operation(KEY_A, "build", operation_name(START), fill)
    assert list((store.root / KEY_A).iterdir()) == []
    assert store.operations() == []


def test_a_second_configure_of_a_key_is_refused_before_anything_is_written(
    tmp_path: Path,
) -> None:
    """A key has one configure; ``fill`` does not even run."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "configure", START)

    def fill(staging: Path) -> Manifest:
        raise AssertionError("fill ran")

    with pytest.raises(FileExistsError, match="configure"):
        store.write_operation(KEY_A, "configure", None, fill)


def test_an_operation_folder_follows_the_umask(tmp_path: Path) -> None:
    """A store shared in CI stays readable: the folders get the mode a plain mkdir gives."""
    store = Store(tmp_path / "store")
    previous = os.umask(0o022)
    try:
        configure = _write(store, KEY_A, "configure", START)
        build = _write(store, KEY_A, "build", START + 1000)
    finally:
        os.umask(previous)
    for operation in (configure, build):
        assert stat.S_IMODE(operation.path.stat().st_mode) == 0o755


def test_a_taken_name_gets_a_suffix(tmp_path: Path) -> None:
    """Two builds that start in one millisecond keep both."""
    store = Store(tmp_path / "store")
    first = _write(store, KEY_A, "build", START)
    second = _write(store, KEY_A, "build", START)
    third = _write(store, KEY_A, "build", START)
    name = operation_name(START)
    assert [first.name, second.name, third.name] == [name, f"{name}-2", f"{name}-3"]
    assert second.started == first.started


def test_the_tree_and_the_content_file_are_written_once(tmp_path: Path) -> None:
    """The first capture of a key wins; a missing content file is reported, not raised."""
    store = Store(tmp_path / "store")
    store.keep_tree(KEY_A, Tree(build_dir="/a/build", cmake_version="4.4.4", generator="Ninja"))
    store.keep_tree(KEY_A, Tree(build_dir="/a/build", cmake_version="4.5.1", generator="Ninja"))
    assert store.tree(KEY_A) == Tree(build_dir="/a/build", cmake_version="4.4.4", generator="Ninja")
    assert store.tree(KEY_B) is None

    source = tmp_path / "data" / CONTENT_A
    source.parent.mkdir(parents=True)
    source.write_text('{"first": true}')
    assert store.keep_content(KEY_A, source)
    source.write_text('{"first": false}')
    assert store.keep_content(KEY_A, source)
    assert json.loads((store.root / KEY_A / CONTENT_A).read_text()) == {"first": True}
    assert not store.keep_content(KEY_B, tmp_path / "data" / CONTENT_B)
    assert not (store.root / KEY_B / "content").exists()


def test_operations_come_oldest_first_across_keys(tmp_path: Path) -> None:
    """Times order them, not names; runs, staging leftovers and unfinished folders are not read."""
    store = Store(tmp_path / "store")
    a_configure = _write(store, KEY_A, "configure", START)
    a_build = _write(store, KEY_A, "build", START + 1000)
    b_configure = _write(store, KEY_B, "configure", START)
    b_build = _write(store, KEY_B, "build", START + 3_600_000)
    a_test = _write(store, KEY_A, "test", START + 3_700_000)
    store.write_run(_run("20261031T120000.000Z-000001"))
    (store.root / KEY_A / ".staging-x").mkdir()
    (store.root / KEY_A / "build" / operation_name(START + 2000)).mkdir()
    (store.root / "notes").mkdir()

    assert store.keys() == [KEY_A, KEY_B]
    assert store.operations() == [a_configure, a_build, b_configure, b_build, a_test]
    assert store.operations(("build",)) == [a_build, b_build]
    assert Store(tmp_path / "nothing").operations() == []


def test_a_configure_comes_first_in_its_key_even_after_a_build_that_ran_it(
    tmp_path: Path,
) -> None:
    """A ``cmake --build`` that re-runs CMake starts before its configure's time.

    The configure takes the start of its key's first operation, so the listing and
    ``latest`` show the build after it; other keys still order by time.
    """
    store = Store(tmp_path / "store")
    b_build = _write(store, KEY_B, "build", START - 600_000)
    rerun = _write(store, KEY_A, "build", START - 2000)  # KEY_A's time is START - 1000
    configure = _write(store, KEY_A, "configure", START)
    test = _write(store, KEY_A, "test", START + 1000)
    assert rerun.started < configure.started
    assert store.operations() == [b_build, configure, rerun, test]
    assert store.resolve("latest~1") == rerun
    assert store.resolve("latest", ("configure",)) == configure


def test_references_find_operations(tmp_path: Path) -> None:
    """latest, latest~N, a name or its prefix, a key for its configure, and label:."""
    store = Store(tmp_path / "store")
    configure = _write(store, KEY_A, "configure", START)
    first = _write(store, KEY_A, "build", START + 1000, labels=("ci:7",))
    second = _write(store, KEY_A, "build", START + 1000)
    test = _write(store, KEY_A, "test", START + 5000)
    assert store.resolve("latest") == test
    assert store.resolve("latest", ("build",)) == second
    assert store.resolve("latest~1", ("build",)) == first
    assert store.resolve(operation_name(START + 1000)) == first, "a whole name is no prefix"
    assert store.resolve(f"{operation_name(START + 1000)}-2") == second
    assert store.resolve(KEY_A[:-3]) == configure
    assert store.resolve("label:ci:7") == first
    assert store.resolve_key("latest") == KEY_A


def test_references_that_find_nothing_say_why(tmp_path: Path) -> None:
    """Nothing found, too far back, no such label and an ambiguous prefix are distinct."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START)
    _write(store, KEY_A, "build", START + 1000)
    with pytest.raises(UnknownReferenceError, match="no operation matches 'zzz'"):
        store.resolve("zzz")
    with pytest.raises(UnknownReferenceError, match="only 2 operation"):
        store.resolve("latest~2")
    with pytest.raises(UnknownReferenceError, match="no operation labelled 'nope'"):
        store.resolve("label:nope")
    with pytest.raises(UnknownReferenceError, match="ambiguous"):
        store.resolve(operation_name(START)[:10])
    with pytest.raises(UnknownReferenceError, match="only 0 operation"):
        store.resolve("latest", ("test",))
    with pytest.raises(UnknownReferenceError, match="no configure key matches"):
        store.resolve_key("1999")


def test_a_whole_name_that_two_keys_share_is_ambiguous(tmp_path: Path) -> None:
    """Two trees that share a store can build in one millisecond; neither is picked."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START)
    _write(store, KEY_B, "build", START)
    with pytest.raises(UnknownReferenceError, match="is ambiguous"):
        store.resolve(operation_name(START))


def test_a_manifest_of_another_format_or_shape_is_refused(tmp_path: Path) -> None:
    """The store reads its own format only and names the operation."""
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START)
    path = build.path / "manifest.json"
    document = json.loads(path.read_text())
    path.write_text(json.dumps({**document, "format_version": 4}))
    with pytest.raises(StoreFormatError, match="is store format 4; this longpole reads format 5"):
        store.manifest(build)
    path.write_text(json.dumps({**document, "hook": 7}))
    with pytest.raises(StoreFormatError, match="hook"):
        store.manifest(build)


def test_a_pass_takes_the_tests_and_install_between_its_build_and_the_next(
    tmp_path: Path,
) -> None:
    """A test that starts before the build's snippet ends still counts; the newest one wins."""
    store = Store(tmp_path / "store")
    configure = _write(store, KEY_A, "configure", START)
    build = _write(store, KEY_A, "build", START + 1000)
    _write(store, KEY_A, "test", START + 1500)
    test = _write(store, KEY_A, "test", START + 2000)
    install = _write(store, KEY_A, "install", START + 3000)
    later = _write(store, KEY_A, "build", START + 9000)
    _write(store, KEY_A, "test", START + 9500)
    _write(store, KEY_B, "test", START + 4000)
    found = store.pass_for(build)
    assert (found.build, found.configure, found.test, found.install) == (
        build,
        configure,
        test,
        install,
    )
    after = store.pass_for(later)
    assert after.test is not None and after.test.name == operation_name(START + 9500)
    assert after.install is None


def test_a_pass_window_opens_at_its_build_and_closes_at_the_next(tmp_path: Path) -> None:
    """A test that starts with its build is in; one that starts with the next build is not."""
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START + 1000)
    test = _write(store, KEY_A, "test", START + 1000)
    install = _write(store, KEY_A, "install", START + 1000)
    later = _write(store, KEY_A, "build", START + 9000)
    later_test = _write(store, KEY_A, "test", START + 9000)
    later_install = _write(store, KEY_A, "install", START + 9000)
    found = store.pass_for(build)
    assert (found.test, found.install) == (test, install)
    after = store.pass_for(later)
    assert (after.test, after.install) == (later_test, later_install)


def test_a_pass_skips_a_test_listing_and_may_lack_a_configure(tmp_path: Path) -> None:
    """``ctest -N`` ran no test; a build whose configure was lost has none."""
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START + 1000)
    test = _write(store, KEY_A, "test", START + 2000)
    _write(store, KEY_A, "test", START + 3000, show_only=True)
    found = store.pass_for(build)
    assert found.configure is None
    assert found.test == test


def test_pruning_keys_by_count_age_and_name(tmp_path: Path) -> None:
    """A key is as old as its newest operation; a pruned key goes whole."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START + 7_200_000)  # newer than everything of KEY_B
    _write(store, KEY_B, "build", START + 3_600_500)
    assert store.prune_keys(keep=1) == [KEY_B]
    assert store.keys() == [KEY_A]
    assert store.prune_keys(older_than=timedelta(days=36500)) == []
    assert store.prune_keys(keys=[KEY_A]) == [KEY_A]
    assert store.keys() == []


def test_pruning_a_build_takes_its_report_tests_and_installs(tmp_path: Path) -> None:
    """What belongs to its pass goes with it, so the build before does not inherit it."""
    store = Store(tmp_path / "store")
    configure = _write(store, KEY_A, "configure", START)
    first = _write(store, KEY_A, "build", START + 1000)
    first_test = _write(store, KEY_A, "test", START + 2000)
    build = _write(store, KEY_A, "build", START + 5000)
    test = _write(store, KEY_A, "test", START + 6000)
    install = _write(store, KEY_A, "install", START + 7000)
    later = _write(store, KEY_A, "build", START + 9000)
    later_test = _write(store, KEY_A, "test", START + 9500)
    report = store.root / KEY_A / "reports" / str(build.name)
    report.mkdir(parents=True)
    assert store.prune_build(build) == [
        build.id,
        f"{KEY_A}/reports/{build.name}",
        test.id,
        install.id,
    ]
    assert store.operations() == [configure, first, first_test, later, later_test]
    assert store.pass_for(first).test == first_test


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


def test_run_references_resolve_by_id_label_and_path(tmp_path: Path) -> None:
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


def test_runs_and_keys_live_side_by_side(tmp_path: Path) -> None:
    """``runs/`` is not a key, and a key holds no run."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START)
    _three_runs(store)
    assert store.keys() == [KEY_A]
    assert len(store.run_summaries()) == 3
    assert sorted(path.name for path in store.root.iterdir()) == sorted([KEY_A, "runs"])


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
        store.prune_keys(keep=-1)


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
