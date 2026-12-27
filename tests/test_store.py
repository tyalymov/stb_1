"""The store keeps operations by configure key, and finds them again by reference."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from longpole.errors import StoreFormatError, UnknownReferenceError
from longpole.model import Manifest, Tree
from longpole.store import (
    Operation,
    OperationKind,
    Pruned,
    Store,
    configure_key,
    key_time,
    operation_name,
    operation_time,
)
from tests.support.text import normalize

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
        return Manifest(hook="manual", labels=labels)

    name = None if kind == "configure" else operation_name(start_ms)
    before = set(store.operations())
    store.write_operation(key, kind, name, fill)
    (operation,) = set(store.operations()) - before
    return operation


def test_an_operation_is_written_whole_with_its_manifest_last(tmp_path: Path) -> None:
    """The folder holds the snippets and the manifest; nothing of the staging stays."""
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START, labels=("ci",))
    assert build.id == f"{KEY_A}/build/{operation_name(START)}"
    assert build.path == store.root / KEY_A / "build" / operation_name(START)
    assert sorted(path.name for path in build.path.iterdir()) == ["build-1.json", "manifest.json"]
    assert [path.name for path in build.snippet_paths()] == ["build-1.json"]
    assert store.manifest(build) == Manifest(hook="manual", labels=("ci",))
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

    assert not store.write_operation(KEY_A, "configure", None, fill)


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
    """Builds that start in one millisecond are all kept, in the order of their suffixes."""
    store = Store(tmp_path / "store")
    builds = [_write(store, KEY_A, "build", START) for _ in range(10)]
    name = operation_name(START)
    assert [build.name for build in builds] == [name, *(f"{name}-{n}" for n in range(2, 11))]
    assert builds[1].started == builds[0].started
    assert store.operations() == builds


def test_the_tree_and_the_content_file_are_written_once(tmp_path: Path) -> None:
    """The first capture of a key wins; a missing content file is reported, not raised."""
    store = Store(tmp_path / "store")
    first = Tree(build_dir="/a/build", source_dir="/a", cmake_version="4.4.4", generator="Ninja")
    store.keep_tree(KEY_A, first)
    store.keep_tree(KEY_A, replace(first, cmake_version="4.5.1"))
    assert store.tree(KEY_A) == first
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
    """Times order them, not names; staging, unfinished and foreign folders are not read."""
    store = Store(tmp_path / "store")
    a_configure = _write(store, KEY_A, "configure", START)
    a_build = _write(store, KEY_A, "build", START + 1000)
    b_configure = _write(store, KEY_B, "configure", START)
    b_build = _write(store, KEY_B, "build", START + 3_600_000)
    a_test = _write(store, KEY_A, "test", START + 3_700_000)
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

    The configure takes the start of its key's first operation, so the listing shows the
    build after it; other keys still order by time.
    """
    store = Store(tmp_path / "store")
    b_build = _write(store, KEY_B, "build", START - 600_000)
    rerun = _write(store, KEY_A, "build", START - 2000)  # KEY_A's time is START - 1000
    configure = _write(store, KEY_A, "configure", START)
    test = _write(store, KEY_A, "test", START + 1000)
    assert rerun.started < configure.started
    assert store.operations() == [b_build, configure, rerun, test]


def test_references_find_builds(tmp_path: Path) -> None:
    """latest, latest~N, a whole name and label: name builds; a later test run is no build."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "configure", START)
    first = _write(store, KEY_A, "build", START + 1000, labels=("ci:7",))
    second = _write(store, KEY_A, "build", START + 1000)
    _write(store, KEY_A, "test", START + 5000)
    assert store.find_build("latest") == second
    assert store.find_build("latest~1") == first
    assert store.find_build(operation_name(START + 1000)) == first, "a whole name is no prefix"
    assert store.find_build(f"{operation_name(START + 1000)}-2") == second
    assert store.find_build("label:ci:7") == first


def test_a_build_id_is_a_reference(tmp_path: Path) -> None:
    """``<key>/build/<name>`` names one build; the id of a configure names none."""
    store = Store(tmp_path / "store")
    configure = _write(store, KEY_A, "configure", START)
    first = _write(store, KEY_A, "build", START + 1000)
    second = _write(store, KEY_A, "build", START + 1000)
    for build in (first, second):
        assert store.find_build(build.id) == build
    message = f"no build matches {configure.id!r}"
    with pytest.raises(UnknownReferenceError, match=re.escape(message)):
        store.find_build(configure.id)


def test_references_that_find_nothing_say_why(tmp_path: Path) -> None:
    """Nothing found, too far back, no such label and an ambiguous prefix are distinct."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START)
    later = _write(store, KEY_A, "build", START + 1000)
    assert store.find_build(operation_name(START + 1000)[:19]) == later, "a unique prefix"
    with pytest.raises(UnknownReferenceError, match="no build matches 'zzz'"):
        store.find_build("zzz")
    with pytest.raises(UnknownReferenceError, match=re.escape("the store has only 2 build(s)")):
        store.find_build("latest~2")
    with pytest.raises(UnknownReferenceError, match="no build labelled 'nope'"):
        store.find_build("label:nope")
    prefix = operation_name(START)[:10]
    with pytest.raises(UnknownReferenceError, match=f"{prefix!r} is ambiguous"):
        store.find_build(prefix)


def test_a_whole_name_that_two_keys_share_is_ambiguous(tmp_path: Path) -> None:
    """Two trees that share a store can build in one millisecond; neither is picked."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START)
    _write(store, KEY_B, "build", START)
    name = operation_name(START)
    with pytest.raises(UnknownReferenceError) as caught:
        store.find_build(name)
    message = normalize(str(caught.value))
    assert f"{name!r} is ambiguous" in message
    assert f"{KEY_A}/build/{name}" in message
    assert f"{KEY_B}/build/{name}" in message
    assert store.find_build(f"{KEY_B}/build/{name}").key == KEY_B, "the id tells them apart"


def test_a_store_that_is_a_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "report.db"
    path.write_text("")
    with pytest.raises(StoreFormatError, match="is not a store directory"):
        Store(path).keys()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"format_version": 2}, "is store format 2; this longpole reads format 1"),
        ({"hook": 7}, "field 'hook' must be a string"),
        ({"labels": ["a", 4]}, "field 'labels' must be an array of strings"),
        ({"host": []}, "field 'host' must be an object"),
        ({"surprise": 1}, "unknown field 'surprise'"),
    ],
)
def test_a_manifest_of_another_format_or_shape_is_refused(
    tmp_path: Path, change: dict[str, object], message: str
) -> None:
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START)
    path = build.path / "manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}))
    with pytest.raises(StoreFormatError, match=message):
        store.manifest(build)


def test_a_manifest_may_leave_out_what_has_a_default(tmp_path: Path) -> None:
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START)
    (build.path / "manifest.json").write_text('{"format_version": 1, "hook": "manual"}')
    assert store.manifest(build) == Manifest(hook="manual")


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"build_dir": None}, "field 'build_dir' must be a string"),
        ({"surprise": 1}, "missing or unknown field 'surprise'"),
    ],
)
def test_a_tree_file_of_another_shape_is_refused(
    tmp_path: Path, document: dict[str, object], message: str
) -> None:
    store = Store(tmp_path / "store")
    tree = Tree(build_dir="/a/build", source_dir=None, cmake_version=None, generator=None)
    store.keep_tree(KEY_A, tree)
    path = store.root / KEY_A / "tree.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **document}))
    with pytest.raises(StoreFormatError, match=message):
        store.tree(KEY_A)


def test_a_tree_file_has_every_field(tmp_path: Path) -> None:
    path = tmp_path / KEY_A / "tree.json"
    path.parent.mkdir()
    path.write_text('{"build_dir": "/a/build", "source_dir": null, "cmake_version": null}')
    with pytest.raises(StoreFormatError, match="missing or unknown field 'generator'"):
        Store(tmp_path).tree(KEY_A)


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
    """A test that starts with its build is in; one that starts with the next build is not.

    This holds when the next build starts in the same millisecond.
    """
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START + 1000)
    test = _write(store, KEY_A, "test", START + 1000)
    install = _write(store, KEY_A, "install", START + 1000)
    later = _write(store, KEY_A, "build", START + 9000)
    twin = _write(store, KEY_A, "build", START + 9000)
    later_test = _write(store, KEY_A, "test", START + 9000)
    later_install = _write(store, KEY_A, "install", START + 9000)
    assert store.operations() == [build, test, install, later, twin, later_test, later_install]
    found = store.pass_for(build)
    assert (found.test, found.install) == (test, install)
    shadowed = store.pass_for(later)
    assert (shadowed.test, shadowed.install) == (None, None)
    after = store.pass_for(twin)
    assert (after.test, after.install) == (later_test, later_install)


def test_a_pass_skips_a_test_listing_and_may_lack_a_configure(tmp_path: Path) -> None:
    """``ctest -N`` ran no test; a build whose configure was lost has none.

    A run older than the one taken is not read, so a broken one does no harm.
    """
    store = Store(tmp_path / "store")
    build = _write(store, KEY_A, "build", START + 1000)
    older = _write(store, KEY_A, "test", START + 1500)
    older.snippet_paths()[0].write_text("{", encoding="utf-8")
    test = _write(store, KEY_A, "test", START + 2000)
    _write(store, KEY_A, "test", START + 3000, show_only=True)
    found = store.pass_for(build)
    assert found.configure is None
    assert found.test == test


def test_a_key_is_as_old_as_its_newest_operation(tmp_path: Path) -> None:
    """A key of an old configure with a build of an hour ago stays; a key all old goes whole."""
    store = Store(tmp_path / "store")
    recent = int(time.time() * 1000) - 3_600_000
    _write(store, KEY_A, "configure", START)
    _write(store, KEY_A, "build", recent)
    _write(store, KEY_B, "build", START + 3_600_500)
    assert store.prune(timedelta(days=1)).deleted == (KEY_B,)
    assert store.keys() == [KEY_A]


def test_pruning_deletes_each_old_operation_of_a_key_that_stays(tmp_path: Path) -> None:
    """Every kind but the configure goes by its own start; what is newer than the age stays."""
    store = Store(tmp_path / "store")
    recent = int(time.time() * 1000) - 3_600_000
    configure = _write(store, KEY_A, "configure", START)
    build = _write(store, KEY_A, "build", START + 1000)
    test = _write(store, KEY_A, "test", START + 2000)
    install = _write(store, KEY_A, "install", START + 3000)
    later = _write(store, KEY_A, "build", recent)
    later_test = _write(store, KEY_A, "test", recent + 1000)
    pruned = store.prune(timedelta(days=1))
    assert pruned == Pruned(deleted=(build.id, test.id, install.id), failed=())
    assert store.operations() == [configure, later, later_test]


def test_pruning_keeps_a_recent_key_with_only_a_configure(tmp_path: Path) -> None:
    """A key of an hour ago is within the age, also with no build."""
    store = Store(tmp_path / "store")
    moment = datetime.now(UTC) - timedelta(hours=1)
    key = configure_key(f"content/cmake-{moment:%Y-%m-%dT%H-%M-%S}-0000.json", Path("/c/build"))
    configure = _write(store, key, "configure", int(moment.timestamp() * 1000))
    pruned = store.prune(timedelta(days=30))
    assert pruned == Pruned(deleted=(), failed=())
    assert store.operations() == [configure]


def test_a_key_a_capture_is_writing_into_is_left_alone(tmp_path: Path) -> None:
    """A staging folder keeps its key and is named, with what to do if no capture runs."""
    store = Store(tmp_path / "store")
    busy = _write(store, KEY_A, "build", START)
    _write(store, KEY_B, "build", START + 3_600_500)
    (store.root / KEY_A / ".staging-0123").mkdir()
    pruned = store.prune(timedelta(0))
    assert pruned.deleted == (KEY_B,)
    assert pruned.failed == (
        f"{KEY_A}: left alone, .staging-0123 is there; a capture is writing into it,"
        " or one was killed: then remove that folder",
    )
    assert store.operations() == [busy]


def test_a_folder_that_cannot_be_deleted_does_not_stop_the_prune(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure is reported with its key, and the next key is deleted all the same."""
    store = Store(tmp_path / "store")
    _write(store, KEY_A, "build", START)
    _write(store, KEY_B, "build", START + 3_600_500)
    real_rmtree = shutil.rmtree

    def refuse_key_a(path: Path) -> None:
        if path.name == KEY_A:
            raise PermissionError(13, "Permission denied", str(path))
        real_rmtree(path)

    # The file system is the boundary here: a real refusal needs another user or a mount.
    monkeypatch.setattr(shutil, "rmtree", refuse_key_a)
    pruned = store.prune(timedelta(0))
    assert pruned.deleted == (KEY_B,)
    (failure,) = pruned.failed
    assert failure.startswith(f"{KEY_A}: ")
    assert "Permission denied" in failure
    assert store.keys() == [KEY_A]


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
    with pytest.raises(ValueError, match=re.escape(f"{content!r} is not the name of a CMake")):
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
    """Compact times, operation names and short hashes are not keys."""
    with pytest.raises(ValueError, match=re.escape(f"{name!r} is not a configure key")):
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
    with pytest.raises(ValueError, match=re.escape(f"{name!r} is not an operation name")):
        operation_time(name)
