"""A build and the operations that belong with it, read into a run."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.assemble import assemble_run, select_pass
from longpole.errors import SnippetFormatError, UnknownReferenceError, UsageError
from longpole.plugins import core_cmake
from longpole.plugins.api import AssembleContext, Plugin
from longpole.run import Run
from longpole.store import Store
from tests.support.captures import (
    START_MS,
    IndexSpec,
    StepSpec,
    record_index,
    sample_pass,
    sample_steps,
)


def _steps(tmp_path: Path, *kinds: str) -> list[StepSpec]:
    """The sample snippets of the given kinds, for counting."""
    return [step for kind in kinds for step in sample_steps(kind, tmp_path / "build")]


def _records(
    store: Store,
    build: str = "latest",
    repo_root: Path | None = None,
    plugins: tuple[Plugin, ...] = (),
) -> Run:
    """The run ``analyze`` would read for a build: ``core.cmake``, then ``plugins``."""
    return assemble_run(
        store, select_pass(store, build), (core_cmake.PLUGIN, *plugins), repo_root=repo_root
    )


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


def test_sessions_follow_the_pipeline_with_span_times_host_and_tree(tmp_path: Path) -> None:
    """One session per operation; time is the span of its commands; host and tree come along."""
    ids = _pass(tmp_path, kinds=("configure", "build", "test", "install"))
    run = _records(Store(tmp_path / "store"))
    assert [s.kind for s in run.sessions] == ["configure", "build", "test", "install"]
    assert [s.capture for s in run.sessions] == [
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
    assert build.hook == "postCMakeBuild"
    assert (build.data_version.major, build.data_version.minor) == (1, 2)
    assert build.environment.cmake_version == "4.5.0"
    assert build.environment.generator == "Ninja"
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


def test_labels_are_the_union_of_the_operations_labels(tmp_path: Path) -> None:
    """Labels of the configure and the build end up on the run, first seen first."""
    _pass(tmp_path, kinds=("configure",), labels=("sha:abc", "ci"))
    _pass(tmp_path, kinds=("build",), labels=("ci", "nightly"))
    assert _records(Store(tmp_path / "store")).run.labels == ("sha:abc", "ci", "nightly")


def test_the_newest_build_of_the_store_is_taken_whatever_its_tree(tmp_path: Path) -> None:
    """Two trees in one store: the build that started last makes the run, with its own tree."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "a" / "build", kinds=("configure", "build"))
    newer = sample_pass(
        store, tmp_path / "b" / "build", kinds=("configure", "build"), start_ms=START_MS + 60_000
    )
    run = _records(store)
    assert [s.capture for s in run.sessions] == [newer["configure"], newer["build"]]
    assert run.run.build_dir == str((tmp_path / "b" / "build").resolve())


def test_an_older_build_comes_with_its_own_tests(tmp_path: Path) -> None:
    """A build reference names a build; the tests are those before the next build of the key."""
    ids = _pass(tmp_path)
    newer = _pass(tmp_path, kinds=("build", "test"), start_ms=START_MS + 60_000)
    store = Store(tmp_path / "store")
    run = _records(store, ids["build"].rsplit("/", 1)[1])
    assert [s.capture for s in run.sessions] == [ids["configure"], ids["build"], ids["test"]]
    assert [s.capture for s in _records(store).sessions] == [
        ids["configure"],
        newer["build"],
        newer["test"],
    ]


def test_a_reference_that_names_no_build_is_refused(tmp_path: Path) -> None:
    """A configure key is not a build."""
    ids = _pass(tmp_path, kinds=("configure",))
    with pytest.raises(UnknownReferenceError, match="no operation matches"):
        _records(Store(tmp_path / "store"), ids["configure"].split("/")[0])


def test_a_store_without_a_build_gives_an_empty_run_with_a_warning(tmp_path: Path) -> None:
    """No sessions, no build dir, and the warning names the store."""
    store = tmp_path / "store"
    run = _records(Store(store))
    assert run.sessions == ()
    assert run.run.build_dir is None
    assert run.warnings == (f"no build recorded in {store}",)


def test_plugins_record_core_cmake_ok(tmp_path: Path) -> None:
    """The plugin list holds what ran and how it ended."""
    _pass(tmp_path)
    (status,) = _records(Store(tmp_path / "store")).plugins
    assert (status.id, status.status) == ("core.cmake", "ok")


def test_a_build_without_its_configure_has_no_targets_and_says_why(tmp_path: Path) -> None:
    """A build alone is a usable run; the warning names the key."""
    ids = _pass(tmp_path, kinds=("build",))
    run = _records(Store(tmp_path / "store"))
    key = ids["build"].split("/")[0]
    assert run.targets.nodes == ()
    assert run.warnings == (
        f"configure of {key} not recorded: reconfigure once; the run has no targets",
    )


def test_source_dir_comes_from_the_configure_reply(tmp_path: Path) -> None:
    """The header keeps the source tree CMake reported; paths under it are rooted."""
    _pass(tmp_path)
    run = _records(Store(tmp_path / "store"))
    source = str(tmp_path.resolve())
    assert run.run.build_dir == f"{source}/build"
    assert run.run.source_dir == source
    assert run.run.source_root == source
    assert run.run.source_spellings == (source,)
    assert f"{source}/build" in run.run.build_spellings
    compile_command = next(c for c in run.commands if c.role == "compile")
    assert compile_command.source is not None
    assert compile_command.source.root == "build"


def test_a_corrupt_snippet_fails_core_cmake_and_names_the_file(tmp_path: Path) -> None:
    """The operation stays on disk for a fix; the status says which snippet is broken."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    victim = sorted((tmp_path / "store" / ids["build"]).glob("*.json"))[1]
    victim.write_text("{broken", encoding="utf-8")
    (status,) = _records(Store(tmp_path / "store")).plugins
    assert status.status == "failed"
    assert SnippetFormatError.__name__ in (status.message or "")
    assert victim.name in (status.message or "")


def test_an_unreadable_reply_leaves_the_source_dir_unknown_and_warns(tmp_path: Path) -> None:
    """A broken File API reply does not stop the run; the plugin that reads it fails alone."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    reply = tmp_path / "store" / ids["configure"] / "fileapi"
    for target in reply.glob("codemodel-*.json"):
        target.write_text("{not json", encoding="utf-8")
    run = _records(Store(tmp_path / "store"))
    assert [s.status for s in run.plugins] == ["failed"]
    assert run.run.source_dir is None
    assert any(w.startswith("source directory unknown") for w in run.warnings)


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
    (build,) = record_index(store, tree, IndexSpec(hook="postCMakeBuild", steps=steps)).stored
    run = _records(store)
    first, second, third = (c for c in run.commands if c.role == "compile")
    assert first.trace == build.path / "trace" / "a.json"
    assert (build.path / "trace" / "a.json").is_file()
    assert second.trace is None
    assert third.trace is None
    (reader,) = run.plugins
    assert f"{second.id}: trace file trace/b.json is not in {build.id}" in reader.warnings


def test_repo_root_moves_the_root_source_paths_are_relative_to(tmp_path: Path) -> None:
    """With a repo root one level up, the project's paths gain its directory name."""
    _pass(tmp_path)
    above = tmp_path.resolve().parent
    run = _records(Store(tmp_path / "store"), repo_root=above)
    assert run.run.source_dir == str(tmp_path.resolve())
    assert run.run.source_root == str(above)
    configure = next(c for c in run.commands if c.session == "configure")
    assert (configure.working_dir.root, configure.working_dir.path) == ("source", tmp_path.name)


def test_a_repo_root_that_is_not_an_ancestor_is_refused(tmp_path: Path) -> None:
    """The source directory must lie under the repo root."""
    _pass(tmp_path)
    with pytest.raises(UsageError, match="/elsewhere"):
        _records(Store(tmp_path / "store"), repo_root=Path("/elsewhere"))


class _Probe:
    """Reads the records and writes its own ext."""

    id = "acme.probe"
    version = "1.0"
    api_version = 1
    requires: tuple[str, ...] = ("core.cmake",)

    def assemble(self, ctx: AssembleContext) -> tuple[str, ...]:
        records = ctx.records()
        assert records is not None
        ctx.set_ext({"commands": len(records.commands), "captures": len(ctx.captures)})
        return ()


class _Failing:
    """Writes ext, then fails."""

    id = "acme.failing"
    version = "1.0"
    api_version = 1
    requires: tuple[str, ...] = ("core.cmake",)

    def assemble(self, ctx: AssembleContext) -> tuple[str, ...]:
        ctx.set_ext({"written": True})
        raise RuntimeError("boom")


class _BadExt:
    """Writes ext that JSON cannot hold."""

    id = "acme.badext"
    version = "1.0"
    api_version = 1
    requires: tuple[str, ...] = ("core.cmake",)

    def assemble(self, ctx: AssembleContext) -> tuple[str, ...]:
        ctx.set_ext({"when": object()})
        return ()


def test_a_third_party_plugin_reads_the_records_and_writes_its_own_ext(tmp_path: Path) -> None:
    """It requires core.cmake, sees its commands, and owns an ext key."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure", "build"))
    run = _records(store, plugins=(_Probe(),))
    assert run.ext == {"acme.probe": {"commands": len(run.commands), "captures": 2}}
    assert [(p.id, p.status) for p in run.plugins] == [("core.cmake", "ok"), ("acme.probe", "ok")]


def test_a_failing_plugin_fails_alone(tmp_path: Path) -> None:
    """core.cmake is ok and the failed plugin leaves no ext behind."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure", "build"))
    run = _records(store, plugins=(_Failing(),))
    assert {p.id: p.status for p in run.plugins} == {"core.cmake": "ok", "acme.failing": "failed"}
    assert run.ext == {}
    assert len(run.commands) == len(_steps(tmp_path, "configure", "build"))


def test_ext_data_that_is_not_json_fails_its_plugin_and_not_the_run(tmp_path: Path) -> None:
    """The plugin is recorded as failed where it wrote the data."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure", "build"))
    run = _records(store, plugins=(_BadExt(),))
    assert {p.id: p.status for p in run.plugins} == {"core.cmake": "ok", "acme.badext": "failed"}
    assert run.ext == {}
