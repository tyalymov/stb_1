"""A build and the operations that belong with it, read into a run by core code."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from longpole import records
from longpole.cli import main
from longpole.errors import SnippetFormatError, UnknownReferenceError
from longpole.paths import RootedPath
from longpole.run import Run
from longpole.store import Store
from tests.support.captures import (
    START_MS,
    IndexSpec,
    StepSpec,
    TargetSpec,
    fake_tree,
    record_index,
    sample_pass,
    sample_steps,
)
from tests.support.text import normalize


def _steps(tmp_path: Path, *kinds: str) -> list[StepSpec]:
    """The sample snippets of the given kinds, for counting."""
    return [step for kind in kinds for step in sample_steps(kind, tmp_path / "build")]


def _records(store: Store, build: str = "latest") -> Run:
    """The run ``report`` would read for a build."""
    return records.load(store, store.find_build(build))


def _refuse_reading(monkeypatch: pytest.MonkeyPatch, refused: Path) -> None:
    read_text = Path.read_text

    def refuse(path: Path, encoding: str | None = None) -> str:
        if path == refused:
            raise PermissionError(f"refused: {path}")
        return read_text(path, encoding=encoding)

    monkeypatch.setattr(Path, "read_text", refuse)


def _pass(
    tmp_path: Path,
    *,
    kinds: tuple[str, ...] = ("configure", "build", "test"),
    start_ms: int = START_MS,
    labels: tuple[str, ...] = (),
) -> dict[str, str]:
    """Record a sample pass of ``tmp_path/build`` into ``tmp_path/store``."""
    return sample_pass(
        Store(tmp_path / "store"), tmp_path / "build", kinds=kinds, start_ms=start_ms, labels=labels
    )


def test_sessions_follow_the_pipeline_with_span_times_and_host(tmp_path: Path) -> None:
    """One session per operation; time is the span of its commands; the host comes along."""
    ids = _pass(tmp_path, kinds=("configure", "build", "test", "install"))
    run = _records(Store(tmp_path / "store"))
    assert [s.kind for s in run.sessions] == ["configure", "build", "test", "install"]
    assert [s.operation for s in run.sessions] == [
        ids["configure"],
        ids["build"],
        ids["test"],
        ids["install"],
    ]
    build = run.sessions[1]
    starts = [c.start_ms for c in run.commands if c.session == "build"]
    ends = [c.start_ms + c.duration_ms for c in run.commands if c.session == "build"]
    assert build.start_ms == min(starts)
    assert build.start_ms + build.duration_ms == max(ends)
    assert build.host is not None
    assert build.host.os_name == "macOS"
    assert build.host.logical_cpus == 12


def test_one_command_per_snippet_numbered_by_start(tmp_path: Path) -> None:
    """The command count equals the snippet count, and ids follow the start times."""
    _pass(tmp_path)
    run = _records(Store(tmp_path / "store"))
    assert len(run.commands) == len(_steps(tmp_path, "configure", "build", "test"))
    build = [c for c in run.commands if c.session == "build"]
    assert [c.id for c in build] == [f"build:{n}" for n in range(len(build))]
    assert [c.start_ms for c in build] == sorted(c.start_ms for c in build)
    assert build[0].role == "cmakeBuild"


def test_labels_stay_with_their_session(tmp_path: Path) -> None:
    """Each session has the labels of its operation, in the order they were given."""
    _pass(tmp_path, kinds=("configure",), labels=("sha:abc", "ci"))
    _pass(tmp_path, kinds=("build",), labels=("ci", "nightly"))
    run = _records(Store(tmp_path / "store"))
    assert [s.labels for s in run.sessions] == [("sha:abc", "ci"), ("ci", "nightly")]


def test_the_newest_build_of_the_store_is_taken_whatever_its_tree(tmp_path: Path) -> None:
    """Two trees in one store: the build that started last makes the run, with its own tree."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "a" / "build", kinds=("configure", "build"))
    newer = sample_pass(
        store, tmp_path / "b" / "build", kinds=("configure", "build"), start_ms=START_MS + 60_000
    )
    run = _records(store)
    assert [s.operation for s in run.sessions] == [newer["configure"], newer["build"]]
    assert run.header.tree is not None
    assert run.header.tree.build_dir == str((tmp_path / "b" / "build").resolve())


def test_an_older_build_comes_with_its_own_tests(tmp_path: Path) -> None:
    """A build reference names a build; the tests are those before the next build of the key."""
    ids = _pass(tmp_path)
    newer = _pass(tmp_path, kinds=("build", "test"), start_ms=START_MS + 60_000)
    store = Store(tmp_path / "store")
    run = _records(store, ids["build"].rsplit("/", 1)[1])
    assert [s.operation for s in run.sessions] == [ids["configure"], ids["build"], ids["test"]]
    assert [s.operation for s in _records(store).sessions] == [
        ids["configure"],
        newer["build"],
        newer["test"],
    ]


def test_a_reference_that_names_no_build_is_refused(tmp_path: Path) -> None:
    """A configure key is not a build."""
    ids = _pass(tmp_path, kinds=("configure",))
    key = ids["configure"].split("/")[0]
    with pytest.raises(UnknownReferenceError, match=re.escape(f"no build matches {key!r}")):
        _records(Store(tmp_path / "store"), key)


def test_a_store_without_a_build_gives_an_empty_run_with_a_warning(tmp_path: Path) -> None:
    """No sessions, no build, and the warning names the store."""
    store = tmp_path / "store"
    run = _records(Store(store))
    assert run.sessions == ()
    assert (run.header.build, run.header.tree) == (None, None)
    (warning,) = run.warnings
    assert f"no build recorded in {store}" in normalize(warning)


def test_a_key_without_operations_is_not_a_recorded_operation(tmp_path: Path) -> None:
    """A key folder whose only build was removed holds no operation: the plain warning stands."""
    _pass(tmp_path, kinds=("build",))
    store = Store(tmp_path / "store")
    (build,) = store.operations()
    shutil.rmtree(build.path)
    (warning,) = _records(store).warnings
    warning = normalize(warning)
    assert f"no build recorded in {store.root}" in warning
    assert "other operations" not in warning


def test_a_key_without_its_tree_file_gives_a_run_without_a_tree_and_a_warning(
    tmp_path: Path,
) -> None:
    """Without tree.json the build directory is unknown, so the tests are too; the run says so."""
    ids = _pass(tmp_path)
    key = ids["build"].split("/")[0]
    (tmp_path / "store" / key / "tree.json").unlink()
    run = _records(Store(tmp_path / "store"))
    assert (run.header.tree, run.tests) == (None, ())
    (warning,) = run.warnings
    assert f"{key} has no tree.json" in normalize(warning)


def test_an_operation_without_snippets_stops_the_read_and_names_it(tmp_path: Path) -> None:
    """A folder with a manifest and no snippet is a broken store, not an index error."""
    ids = _pass(tmp_path)
    (test,) = Store(tmp_path / "store").operations(("test",))
    for snippet in test.snippet_paths():
        snippet.unlink()
    with pytest.raises(SnippetFormatError, match=f"{re.escape(ids['test'])} has no snippets"):
        _records(Store(tmp_path / "store"))


def test_the_header_names_the_build_its_key_and_its_tree(tmp_path: Path) -> None:
    """The report of the run is filed under these."""
    ids = _pass(tmp_path)
    run = _records(Store(tmp_path / "store"))
    key, _, name = ids["build"].split("/")
    assert (run.header.build, run.header.key) == (name, key)
    assert run.header.tree is not None
    assert run.header.tree.generator == "Ninja"
    assert run.warnings == ()


def test_a_build_without_its_configure_has_no_targets_and_says_why(tmp_path: Path) -> None:
    """A build alone is a usable run; the warning names the key."""
    ids = _pass(tmp_path, kinds=("build",))
    run = _records(Store(tmp_path / "store"))
    key = ids["build"].split("/")[0]
    assert run.targets.nodes == ()
    (warning,) = run.warnings
    assert f"configure of {key} not recorded" in normalize(warning)


def test_the_source_dir_comes_from_the_tree(tmp_path: Path) -> None:
    """Paths under either tree are rooted."""
    _pass(tmp_path)
    run = _records(Store(tmp_path / "store"))
    source = str(tmp_path.resolve())
    assert run.header.tree is not None
    assert run.header.tree.build_dir == f"{source}/build"
    assert run.header.tree.source_dir == source
    assert run.roots.source == (source,)
    assert f"{source}/build" in run.roots.build
    compile_command = next(c for c in run.commands if c.role == "compile")
    assert compile_command.source is not None
    assert compile_command.source.root == "build"


def test_retargeting_a_symlink_after_capture_leaves_the_run_unchanged(tmp_path: Path) -> None:
    """Both the project and an SDK outside it are recorded through symlinks."""
    old, new, link, sdk = (tmp_path / name for name in ("old", "new", "link", "sdk"))
    old.mkdir()
    new.mkdir()
    link.symlink_to(old)
    sdk.symlink_to(old)
    build = link / "build"
    fake_tree(build)
    store = Store(tmp_path / "store")
    target = TargetSpec(id="a::@1", name="a", type="EXECUTABLE", sources=("a.c", f"{sdk}/x.h"))
    configure = IndexSpec(
        hook="postGenerate", steps=sample_steps("configure", build), targets=(target,)
    )
    record_index(store, build, configure)
    steps = sample_steps("build", build, start_ms=START_MS + 10_000)
    record_index(store, build, IndexSpec(hook="postCMakeBuild", steps=steps))
    before = _records(store)
    for symlink in (link, sdk):
        symlink.unlink()
        symlink.symlink_to(new)
    assert _records(store) == before
    assert before.header.tree is not None
    assert before.header.tree.source_dir == str(old.resolve())
    assert [s.path for s in before.targets.nodes[0].sources] == [
        RootedPath(root="source", path="a.c"),
        RootedPath(root="external", path=f"{sdk}/x.h"),
    ]


def test_a_corrupt_snippet_stops_the_read_and_names_the_file(tmp_path: Path) -> None:
    """The store is broken and must be fixed or pruned; nothing partial comes out."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    victim = sorted((tmp_path / "store" / ids["build"]).glob("*.json"))[1]
    victim.write_text("{broken", encoding="utf-8")
    with pytest.raises(SnippetFormatError, match=re.escape(str(victim))):
        _records(Store(tmp_path / "store"))


def test_a_snippet_without_a_field_stops_the_read_and_names_the_file(tmp_path: Path) -> None:
    """A snippet that is JSON but not v1 data is as broken as one that is not JSON."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    victim = sorted((tmp_path / "store" / ids["build"]).glob("*.json"))[1]
    document = json.loads(victim.read_text(encoding="utf-8"))
    del document["role"]
    victim.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(SnippetFormatError, match=re.escape(str(victim))):
        _records(Store(tmp_path / "store"))


@pytest.mark.parametrize("content", ["{not json", None], ids=["not-json", "missing"])
def test_an_unreadable_codemodel_costs_the_targets_only(
    tmp_path: Path, content: str | None
) -> None:
    """A broken File API reply is a warning; sessions and commands stand."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    reply = tmp_path / "store" / ids["configure"] / "fileapi"
    for codemodel in reply.glob("codemodel-*.json"):
        codemodel.unlink()
        if content is not None:
            codemodel.write_text(content, encoding="utf-8")
    run = _records(Store(tmp_path / "store"))
    assert run.targets.nodes == ()
    assert len(run.commands) == len(_steps(tmp_path, "configure", "build"))
    (warning,) = run.warnings
    assert normalize(warning).startswith("no targets:")


@pytest.mark.parametrize("content", ["{}", None], ids=["no-field", "missing"])
def test_an_unreadable_target_file_costs_the_targets_only(
    tmp_path: Path, content: str | None
) -> None:
    ids = _pass(tmp_path, kinds=("configure", "build"))
    reply = tmp_path / "store" / ids["configure"] / "fileapi"
    for target in reply.glob("target-*.json"):
        target.unlink()
        if content is not None:
            target.write_text(content, encoding="utf-8")
    run = _records(Store(tmp_path / "store"))
    assert run.targets.nodes == ()
    (warning,) = run.warnings
    assert normalize(warning).startswith("no targets:")


@pytest.mark.parametrize(
    ("listing", "cause"),
    [("{not json", "not JSON"), ('{"tests": [{}]}', "field 'name'")],
    ids=["not-json", "test-without-a-name"],
)
def test_an_unreadable_test_listing_costs_the_tests_only(
    tmp_path: Path, listing: str, cause: str
) -> None:
    """A broken ``ctest.json`` is a warning naming its operation; targets and commands stand."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    (tmp_path / "store" / ids["build"] / "ctest.json").write_text(listing, encoding="utf-8")
    run = _records(Store(tmp_path / "store"))
    assert run.tests == ()
    assert len(run.targets.nodes) == 3
    assert len(run.commands) == len(_steps(tmp_path, "configure", "build"))
    (warning,) = run.warnings
    warning = normalize(warning)
    assert f"{ids['build']}: tests not read" in warning
    assert cause in warning


@pytest.mark.parametrize(
    ("name", "lost"),
    [("tree.json", "the build tree and the tests are unknown"), ("ctest.json", "tests not read")],
)
def test_a_malformed_or_refused_tree_or_listing_is_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, lost: str
) -> None:
    ids = _pass(tmp_path, kinds=("configure", "build"))
    key_dir = tmp_path / "store" / ids["configure"].split("/")[0]
    path = key_dir / name if name == "tree.json" else tmp_path / "store" / ids["build"] / name
    path.write_text("{not json", encoding="utf-8")
    malformed = _records(Store(tmp_path / "store"))
    _refuse_reading(monkeypatch, path)
    refused = _records(Store(tmp_path / "store"))
    for run, cause in ((malformed, "not JSON"), (refused, "refused")):
        assert run.tests == ()
        assert len(run.targets.nodes) == 3
        (warning,) = run.warnings
        assert lost in normalize(warning)
        assert cause in normalize(warning)


@pytest.mark.parametrize("damage", ["not-json", "missing", "refused"])
def test_an_unreadable_content_file_costs_the_labels_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """The targets stay, without labels, and the warning names the file."""
    ids = _pass(tmp_path)
    key_dir = tmp_path / "store" / ids["configure"].split("/")[0]
    (content,) = (key_dir / "content").iterdir()
    if damage == "not-json":
        content.write_text("{not json", encoding="utf-8")
    elif damage == "missing":
        content.unlink()
    else:
        _refuse_reading(monkeypatch, content)
    run = _records(Store(tmp_path / "store"))
    assert len(run.targets.nodes) == 3
    assert all(t.labels == () for t in run.targets.nodes)
    (warning,) = run.warnings
    assert f"{content.name}: target labels not read" in normalize(warning)


def test_a_content_path_that_leaves_the_key_is_not_followed(tmp_path: Path) -> None:
    ids = _pass(tmp_path)
    for snippet in (tmp_path / "store" / ids["configure"]).glob("*.json"):
        document = json.loads(snippet.read_text(encoding="utf-8"))
        if "cmakeContent" in document:
            document["cmakeContent"] = "../outside.json"
            snippet.write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "store" / "outside.json").write_text(
        json.dumps({"targets": {"a": {"labels": ["core"]}}}), encoding="utf-8"
    )
    run = _records(Store(tmp_path / "store"))
    assert all(t.labels == () for t in run.targets.nodes)
    (warning,) = run.warnings
    assert "content path '../outside.json' leaves" in normalize(warning)


def test_a_dependency_on_an_unlisted_target_costs_the_targets_only(tmp_path: Path) -> None:
    ids = _pass(tmp_path, kinds=("configure", "build"))
    (target, *_) = (tmp_path / "store" / ids["configure"] / "fileapi").glob("target-*.json")
    document = json.loads(target.read_text(encoding="utf-8"))
    document["dependencies"] = [{"id": "missing::@1"}]
    target.write_text(json.dumps(document), encoding="utf-8")
    report = tmp_path / "report.db"
    assert main(["report", str(tmp_path / "store"), "--output", str(report)]) == 0
    with closing(sqlite3.connect(report)) as db:
        (commands,) = db.execute("SELECT count(*) FROM commands").fetchone()
        (source_dir,) = db.execute(
            "SELECT spelling FROM root_spellings WHERE root = 'source' AND position = 0"
        ).fetchone()
        (warning,) = db.execute("SELECT text FROM warnings WHERE source = 'store'").fetchone()
    assert commands == len(_steps(tmp_path, "configure", "build"))
    assert source_dir == str(tmp_path.resolve())
    assert f"target '{document['name']}' depends on 'missing::@1'" in normalize(warning)


def test_the_run_carries_the_target_graph_of_the_configure_reply(tmp_path: Path) -> None:
    """Nodes and edges come from the reply; labels from the content file the snippets name."""
    ids = _pass(tmp_path)
    key_dir = tmp_path / "store" / ids["configure"].split("/")[0]
    (content,) = (key_dir / "content").iterdir()
    content.write_text(
        json.dumps({"targets": {"a": {"type": "SHARED_LIBRARY", "labels": ["core"]}}})
    )
    run = _records(Store(tmp_path / "store"))
    assert sorted(t.name for t in run.targets.nodes) == ["a", "b", "c"]
    labels = {t.name: t.labels for t in run.targets.nodes}
    assert labels == {"a": ("core",), "b": (), "c": ()}
    assert {t.name: t.artifacts[0].path for t in run.targets.nodes}["c"] == "c"


def test_a_compile_gets_its_stored_trace_and_a_missing_one_is_a_warning(tmp_path: Path) -> None:
    """The trace CMake wrote is in the operation's folder; one CMake named but lost is not."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure",))
    tree = (tmp_path / "build").resolve()
    data = tree / ".cmake" / "instrumentation" / "v1" / "data"
    (data / "trace").mkdir(parents=True)
    (data / "trace" / "a.json").write_text("{}", encoding="utf-8")
    names = iter(("trace/a.json", "trace/b.json"))
    steps = tuple(
        replace(step, trace_file=next(names, None)) if step.role == "compile" else step
        for step in sample_steps("build", tree, start_ms=START_MS + 10_000)
    )
    record_index(store, tree, IndexSpec(hook="postCMakeBuild", steps=steps))
    (build,) = store.operations(("build",))
    run = _records(store)
    first, second, third = (c for c in run.commands if c.role == "compile")
    assert first.trace == build.path / "trace" / "a.json"
    assert (build.path / "trace" / "a.json").is_file()
    assert second.trace is None
    assert third.trace is None
    (_, session) = run.sessions
    assert any("trace/b.json: referenced but missing" in normalize(w) for w in session.warnings)
    (absent,) = run.warnings
    assert f"{second.id}: trace file trace/b.json is not in {build.id}" in normalize(absent)


def test_the_manifest_warnings_of_the_pass_stay_with_their_session(tmp_path: Path) -> None:
    """What capture noted about an operation is in its session, apart from the run's warnings."""
    _pass(tmp_path, kinds=("configure", "build"))
    run = _records(Store(tmp_path / "store"))
    for session in run.sessions:
        (warning,) = session.warnings
        assert "tests not listed" in normalize(warning)
    assert run.warnings == ()


def test_a_plain_build_that_brought_no_steps_says_so_in_its_session(tmp_path: Path) -> None:
    """Its manifest's warning, that the steps may have been dropped, reaches its session."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure",))
    tree = (tmp_path / "build").resolve()
    head = replace(sample_steps("build", tree, start_ms=START_MS + 10_000)[0], role="build")
    record_index(store, tree, IndexSpec(hook="postCTest", steps=(head,)))
    (build,) = store.operations(("build",))
    (_, session) = _records(store).sessions
    assert session.operation == build.id
    (warning,) = session.warnings
    warning = normalize(warning)
    assert "no compile, link or custom step" in warning
    assert "row 22" in warning


def _write_listing(operation: Path, command: list[str] | None, config: str | None = None) -> None:
    """Write a ``ctest.json`` listing one test, ``t``, with or without a command."""
    test: dict[str, object] = {"name": "t", "properties": []}
    if command is not None:
        test["command"] = command
    if config is not None:
        test["config"] = config
    listing = {"kind": "ctestInfo", "tests": [test]}
    (operation / "ctest.json").write_text(json.dumps(listing), encoding="utf-8")


def test_a_build_without_a_listing_takes_the_newest_one_taken_before_it(tmp_path: Path) -> None:
    """A plain ninja build has no listing of its own; an earlier build's beats the configure's.

    The configure's listing lacks the command of a test whose program was not built yet, and
    a later build's listing is not the one the build ran with.
    """
    first = _pass(tmp_path, kinds=("configure", "build"))
    second = _pass(tmp_path, kinds=("build",), start_ms=START_MS + 60_000)
    twin = _pass(tmp_path, kinds=("build",), start_ms=START_MS + 60_000)
    third = _pass(tmp_path, kinds=("build",), start_ms=START_MS + 120_000)
    store = Store(tmp_path / "store")
    tree = (tmp_path / "build").resolve()
    _write_listing(store.root / first["configure"], None)
    _write_listing(store.root / first["build"], [f"{tree}/c"])
    _write_listing(store.root / twin["build"], [f"{tree}/c", "--twin"])
    _write_listing(store.root / third["build"], [f"{tree}/c", "--new"])

    def argv(build: str) -> tuple[str, ...] | None:
        (test,) = _records(store, build.rsplit("/", 1)[1]).tests
        return test.argv

    assert argv(first["build"]) == (f"{tree}/c",)
    assert argv(second["build"]) == (f"{tree}/c",)
    assert argv(third["build"]) == (f"{tree}/c", "--new")
    (store.root / first["build"] / "ctest.json").unlink()
    assert argv(second["build"]) is None, "the configure's listing is the last resort"


def test_a_build_does_not_take_the_listing_of_another_configuration(tmp_path: Path) -> None:
    first = _pass(tmp_path, kinds=("configure", "build"))
    second = _pass(tmp_path, kinds=("build",), start_ms=START_MS + 60_000)
    store = Store(tmp_path / "store")
    program = f"{(tmp_path / 'build').resolve()}/c"
    _write_listing(store.root / first["configure"], None)
    _write_listing(store.root / first["build"], [program], "Release")

    def argv(*configs: str) -> tuple[str, ...] | None:
        for build, config in zip((first["build"], second["build"]), configs, strict=True):
            for path in (store.root / build).glob("*-*.json"):
                snippet = json.loads(path.read_text("utf-8")) | {"config": config}
                path.write_text(json.dumps(snippet), encoding="utf-8")
        (test,) = _records(store, second["build"].rsplit("/", 1)[1]).tests
        return test.argv

    assert argv("Release", "Release") == (program,)
    assert argv("Release", "Debug") is None
