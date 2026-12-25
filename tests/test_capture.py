"""`longpole capture`, the callback, and how it stores what an index delivers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from longpole import records
from longpole.cli import main
from longpole.cmake import fileapi
from longpole.jsonfields import Fields
from longpole.paths import RootedPath
from longpole.store import Operation, Store, operation_name
from tests.conftest import PROJECTS, cmake_version_of, make_project
from tests.support.captures import (
    CONTENT,
    SAMPLE_TARGETS,
    START_MS,
    IndexSpec,
    fake_tree,
    record_index,
    sample_steps,
)
from tests.support.cmake import (
    CMakeProject,
    InstrumentationQuery,
    clang_with_traces,
    instrumentation_options,
)
from tests.support.text import normalize

CHAIN_BUILD_ROLES = {"custom": 3, "compile": 3, "link": 3, "cmakeBuild": 1}
KEY = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.\d{4}_([0-9a-f]{6})$")
EVERY_HOOK = (
    "postGenerate",
    "postCMakeBuild",
    "postCMakeInstall",
    "postCMakeWorkflow",
    "postCTest",
)
"""Every hook `enable` requests."""


def _instrument(project: CMakeProject, store: Path, *hooks: str, label: str | None = None) -> None:
    """Point a test project at the real callback and at a store of the test's own."""
    callback = f'{sys.executable} -m longpole capture --store "{store}"'
    if label is not None:
        callback += f" --label {label}"
    project.write_query(
        InstrumentationQuery(
            hooks=hooks,
            callbacks=(callback,),
            options=instrumentation_options(cmake_version_of(project.cmake)),
        )
    )


def _roles(operation: Operation) -> dict[str, int]:
    """Count the snippets of an operation by role."""
    counts: dict[str, int] = {}
    for path in operation.snippet_paths():
        role = json.loads(path.read_text("utf-8"))["role"]
        counts[role] = counts.get(role, 0) + 1
    return counts


def _kinds(store: Store) -> list[str]:
    """The kinds of the stored operations, oldest first."""
    return [op.kind for op in store.operations()]


def _target_names(operation: Operation) -> list[str]:
    """Names of the targets in the File API reply a configure holds."""
    reply = fileapi.read_reply(operation.path / "fileapi")
    assert reply is not None
    (configuration,) = Fields(reply.codemodel).objects("configurations")
    return sorted(target.string("name") for target in configuration.objects("targets"))


def _head_start(operation: Operation, role: str) -> int:
    """The ``timeStart`` of the operation's snippet of a role."""
    for path in operation.snippet_paths():
        snippet = json.loads(path.read_text("utf-8"))
        if snippet["role"] == role:
            return int(snippet["timeStart"])
    raise AssertionError(f"no {role} snippet in {operation.id}")


@pytest.mark.cmake
@pytest.mark.slow
def test_a_full_pass_lands_under_one_configure_key(tmp_path: Path, cmake_binary: Path) -> None:
    """Configure, build, ctest and install give one key with all four and the tree's files."""
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK, label="nightly")
    fileapi.write_query(project.build_dir)
    project.configure()
    built = project.build()
    project.run_ctest()
    project.install(tmp_path / "prefix")

    store = Store(store_dir)
    (key,) = store.keys()
    match = KEY.match(key)
    assert match is not None
    resolved = project.build_dir.resolve()
    assert match[1] == hashlib.sha256(os.fsencode(resolved)).hexdigest()[:6]
    assert _kinds(store) == ["configure", "build", "test", "install"]
    configure, build, test, install = store.operations()
    assert f"recorded {build.id} (3 snippets)" in normalize(built.stderr)

    tree = store.tree(key)
    assert tree is not None
    assert tree.build_dir == str(resolved)
    assert tree.generator == "Ninja"
    assert tree.cmake_version == ".".join(map(str, cmake_version_of(cmake_binary)))

    assert _roles(configure) == {"configure": 1, "generate": 1}
    assert _target_names(configure) == ["hello"]
    assert (configure.path / "ctest.json").is_file()
    assert _roles(build) == {"cmakeBuild": 1, "compile": 1, "link": 1}
    assert (build.path / "ctest.json").is_file()
    assert not (build.path / "fileapi").exists(), "only a configure keeps the reply"
    assert build.name == operation_name(_head_start(build, "cmakeBuild"))
    assert _roles(test) == {"ctest": 1, "test": 1}
    assert test.name == operation_name(_head_start(test, "ctest"))
    assert _roles(install) == {"cmakeInstall": 1}
    assert list((store_dir / key / "content").glob("cmake-*.json"))

    for operation, hook in zip(
        (configure, build, test, install),
        ("postGenerate", "postCMakeBuild", "postCTest", "postCMakeInstall"),
        strict=True,
    ):
        manifest = store.manifest(operation)
        assert manifest.hook == hook
        assert manifest.labels == ("nightly",)
        assert manifest.warnings == ()
        assert manifest.host is not None
        # The index's own trace goes with the operation of its hook.
        assert len(list((operation.path / "trace").glob("trace-*.json"))) == 1


@pytest.mark.cmake
@pytest.mark.slow
def test_a_reconfigure_starts_a_new_key(tmp_path: Path, cmake_binary: Path) -> None:
    """Each configure writes a new content file, also when nothing changed."""
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    project.configure()
    project.build()
    project.configure()
    project.build()

    store = Store(store_dir)
    first, second = store.keys()
    assert [(op.key, op.kind) for op in store.operations()] == [
        (first, "configure"),
        (first, "build"),
        (second, "configure"),
        (second, "build"),
    ]
    assert first[-6:] == second[-6:], "one tree, one hash"


@pytest.mark.cmake
@pytest.mark.slow
def test_a_plain_build_tool_run_is_stored_with_the_next_hook(
    tmp_path: Path, cmake_binary: Path, generator: str
) -> None:
    """``ninja`` or ``make`` fires no hook; its build arrives with ctest's and keeps its key."""
    project = make_project("workflow", tmp_path, cmake_binary, generator)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    project.configure()
    project.run_build_tool()
    project.waited_snippet("build")
    assert _kinds(Store(store_dir)) == ["configure"]
    project.run_ctest()

    store = Store(store_dir)
    (key,) = store.keys()
    _, build, test = store.operations()
    assert (build.key, build.kind, test.kind) == (key, "build", "test")
    assert store.manifest(build).hook == "postCTest"
    assert _roles(build) == {"build": 1, "compile": 1, "link": 1}
    assert build.name == operation_name(_head_start(build, "build"))
    assert store.pass_for(build).test == test


@pytest.mark.cmake
@pytest.mark.slow
def test_a_plain_build_after_a_cmake_build_takes_that_builds_test_listing(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """The plain run has no listing; the earlier build's names the test's program.

    The configure listed the tests before ``hello`` existed, so its listing has no command
    (docs/cmake-behaviors.md, row 16).
    """
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    project.configure()
    project.build()
    source = project.source_dir / "hello.c"
    source.write_text(source.read_text(encoding="utf-8") + "\n/* changed */\n", encoding="utf-8")
    project.run_build_tool()
    project.waited_snippet("build")
    project.run_ctest()

    store = Store(store_dir)
    configure, _, plain, _ = store.operations()
    assert _roles(plain) == {"build": 1, "compile": 1, "link": 1}
    assert not (plain.path / "ctest.json").exists()
    (listed,) = json.loads((configure.path / "ctest.json").read_text("utf-8"))["tests"]
    assert "command" not in listed
    (test,) = records.load(store, plain, repo_root=None).tests
    assert test.program == RootedPath(root="build", path="hello")


@pytest.mark.cmake
@pytest.mark.slow
def test_a_plain_build_followed_at_once_by_an_install_loses_its_steps_and_says_so(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """``ninja && cmake --install``: the install's hook fires before ninja's build snippet.

    The compile and link are dropped then with a warning; the build snippet comes with the
    next hook as a build of its own, whose manifest and run say that steps may be lost
    (docs/cmake-behaviors.md, row 22).
    """
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    project.configure()
    project.run_build_tool()
    installed = project.install(tmp_path / "prefix")
    if "no build, test run or install holds them" not in normalize(installed.stderr):
        pytest.skip("the build snippet was written before the install's hook fired this time")
    project.run_ctest()

    store = Store(store_dir)
    (build,) = store.operations(("build",))
    assert _roles(build) == {"build": 1}
    (warning,) = store.manifest(build).warnings
    assert "row 22" in normalize(warning)
    assert f"{build.id}: {warning}" in records.load(store, build, repo_root=None).warnings


@pytest.mark.cmake
@pytest.mark.slow
def test_a_plain_build_and_the_reconfigure_it_runs_land_under_their_own_keys(
    tmp_path: Path, cmake_binary: Path, generator: str
) -> None:
    """One postGenerate index holds the old key's build and the new key's configure.

    The first ``ninja`` or ``make`` run fires no hook. The second re-runs CMake because
    CMakeLists.txt changed, and the index of that re-run sweeps up the first run's build
    too. Each operation lands under the key its snippets name. Under Ninja the second
    run's build starts before the configure it re-runs ends, yet the configure comes first
    in its key.
    """
    project = make_project("workflow", tmp_path, cmake_binary, generator)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    project.configure()
    project.run_build_tool()
    project.waited_snippet("build")
    with (project.source_dir / "CMakeLists.txt").open("a", encoding="utf-8") as cmakelists:
        cmakelists.write("# edited\n")
    project.run_build_tool()
    project.waited_snippet("build")
    project.run_ctest()

    store = Store(store_dir)
    old, new = store.keys()
    listed = store.operations()
    assert [(op.key, op.kind, store.manifest(op).hook) for op in listed] == [
        (old, "configure", "postGenerate"),
        (old, "build", "postGenerate"),
        (new, "configure", "postGenerate"),
        (new, "build", "postCTest"),
        (new, "test", "postCTest"),
    ]
    assert store.resolve("latest~1") == listed[3]


@pytest.mark.cmake
@pytest.mark.slow
def test_an_install_through_the_build_is_stored_with_its_build(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """``cmake --build --target install`` writes its install step inside the build."""
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    project.configure(f"-DCMAKE_INSTALL_PREFIX={tmp_path / 'prefix'}")
    installed = project.build("--target", "install")

    (build,) = Store(store_dir).operations(("build",))
    assert _roles(build) == {"cmakeBuild": 1, "compile": 1, "link": 1, "install": 1}
    assert "not recorded" not in normalize(installed.stderr)


@pytest.mark.cmake
@pytest.mark.slow
def test_a_workflow_stores_its_steps_and_not_the_empty_workflow_index(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """`cmake --workflow` fires the per-step hooks; its own index is empty and stores nothing."""
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *EVERY_HOOK)
    said = project.workflow("all")

    store = Store(store_dir)
    assert _kinds(store) == ["configure", "build", "test"]
    assert [store.manifest(op).hook for op in store.operations()] == [
        "postGenerate",
        "postCMakeBuild",
        "postCTest",
    ]
    assert "postCMakeWorkflow: empty index, nothing recorded" in normalize(said.stderr)


@pytest.mark.cmake
@pytest.mark.slow
def test_a_tree_configured_before_the_query_records_nothing_until_configured_again(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Its snippets name no content file, so there is no key; the warning says what to do."""
    project = make_project("chain", tmp_path, cmake_binary)
    project.configure()
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postGenerate", "postCMakeBuild")
    built = project.build()

    assert Store(store_dir).keys() == []
    said = normalize(built.stderr)
    assert "configure it once more" in said
    assert "postCMakeBuild: nothing recorded" in said

    project.configure()
    project.build()
    store = Store(store_dir)
    assert _kinds(store) == ["configure", "build"]
    assert _roles(store.operations()[1]) == CHAIN_BUILD_ROLES


@pytest.mark.cmake
@pytest.mark.slow
def test_a_build_tree_with_a_space_in_its_path_is_recorded(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """CMake hands the index path to the callback intact even when the path has a space."""
    root = tmp_path / "with space"
    source = root / "src"
    shutil.copytree(PROJECTS / "chain", source)
    project = CMakeProject(
        source_dir=source,
        build_dir=root / "build dir",
        cmake=cmake_binary,
        generator="Ninja",
        capture_root=root / "capture",
    )
    store_dir = root / "store"
    _instrument(project, store_dir, "postCMakeBuild")
    fileapi.write_query(project.build_dir)
    project.configure()
    project.build()

    store = Store(store_dir)
    # Only the build hook is registered, so the configure arrives in its index too.
    configure, build = store.operations()
    assert (configure.kind, build.kind) == ("configure", "build")
    assert _roles(build) == CHAIN_BUILD_ROLES
    assert _target_names(configure) == ["a", "b", "c"], "the reply goes with the configure"
    tree = store.tree(build.key)
    assert tree is not None
    assert tree.build_dir == str(project.build_dir.resolve())


@pytest.mark.cmake
@pytest.mark.slow
def test_compile_traces_are_stored_with_their_build(tmp_path: Path, cmake_binary: Path) -> None:
    """With -ftime-trace and compileTrace, each compile's trace lies in its build's folder."""
    if cmake_version_of(cmake_binary)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postGenerate", "postCMakeBuild")
    project.configure(*clang_with_traces())
    project.build()

    (build,) = Store(store_dir).operations(("build",))
    assert len(list((build.path / "compile-trace").glob("*.json"))) == 3


@pytest.mark.cmake
@pytest.mark.slow
def test_a_configure_stores_the_test_listing(tmp_path: Path, cmake_binary: Path) -> None:
    """The configure of a project with tests holds ctest's listing for the tree."""
    project = make_project("with_tests", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postGenerate")
    project.configure()

    store = Store(store_dir)
    (configure,) = store.operations()
    listing = json.loads((configure.path / "ctest.json").read_text())
    tests = listing["tests"]
    assert sorted(test["name"] for test in tests) == ["failing", "fast", "medium", "slow"]
    build = str(project.build_dir.resolve())
    for test in tests:
        (working_dir,) = (
            p["value"] for p in test["properties"] if p["name"] == "WORKING_DIRECTORY"
        )
        assert working_dir == build
    assert store.manifest(configure).warnings == ()


def test_a_sample_pass_is_stored_with_its_files_and_manifests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each index stores its operation; the key keeps one tree.json and one content file."""
    build_dir = fake_tree(tmp_path / "build")
    store = Store(tmp_path / "store")
    configure = record_index(
        store,
        build_dir,
        IndexSpec(
            hook="postGenerate",
            steps=sample_steps("configure", build_dir),
            trace="trace/trace-1.json",
        ),
        labels=("ci",),
    )
    fileapi.reply_dir(build_dir).mkdir(parents=True)
    (fileapi.reply_dir(build_dir) / "index-1.json").write_text("{}")
    build = record_index(
        store,
        build_dir,
        IndexSpec(
            hook="postCMakeBuild",
            steps=sample_steps("build", build_dir, start_ms=START_MS + 5000),
            trace="trace/trace-2.json",
        ),
    )

    (key,) = store.keys()
    key_dir = store.root / key
    assert sorted(path.name for path in key_dir.iterdir()) == [
        "build",
        "configure",
        "content",
        "tree.json",
    ]
    assert json.loads((key_dir / "tree.json").read_text()) == {
        "build_dir": str(build_dir),
        "cmake_version": "4.5.0",
        "generator": "Ninja",
    }
    assert [path.name for path in (key_dir / "content").iterdir()] == [Path(CONTENT).name]

    (stored_configure,) = configure.stored
    assert stored_configure.path == key_dir / "configure"
    assert (stored_configure.path / "trace" / "trace-1.json").is_file()
    manifest = json.loads((stored_configure.path / "manifest.json").read_text())
    assert manifest == {
        "format_version": 1,
        "tool_version": manifest["tool_version"],
        "hook": "postGenerate",
        "labels": ["ci"],
        "host": manifest["host"],
        "warnings": ["tests not listed: the build cache names no ctest"],
    }
    assert manifest["host"]["numberOfLogicalCPU"] == 12

    (stored_build,) = build.stored
    assert stored_build.name == operation_name(START_MS + 5000)
    assert len(stored_build.snippet_paths()) == len(sample_steps("build", build_dir))
    assert (stored_build.path / "trace" / "trace-2.json").is_file()
    assert not (stored_build.path / "fileapi").exists()
    (warning,) = build.warnings
    assert "names no ctest" in normalize(warning)


def test_two_builds_in_one_index_go_to_two_folders_and_the_newest_keeps_the_trace(
    tmp_path: Path,
) -> None:
    """CMake 4.5 delivers an interrupted build with the next one; each keeps its own steps."""
    build_dir = fake_tree(tmp_path / "build")
    store = Store(tmp_path / "store")
    first = sample_steps("build", build_dir)
    second = sample_steps("build", build_dir, start_ms=START_MS + 5000)
    recording = record_index(
        store,
        build_dir,
        IndexSpec(hook="postCMakeBuild", steps=(*first, *second), trace="trace/trace-1.json"),
    )
    older, newer = recording.stored
    assert (older.name, newer.name) == (operation_name(START_MS), operation_name(START_MS + 5000))
    assert len(older.snippet_paths()) == len(first)
    assert len(newer.snippet_paths()) == len(second)
    assert not (older.path / "trace").exists()
    assert (newer.path / "trace" / "trace-1.json").is_file()
    assert store.manifest(older).warnings == ()
    (warning,) = store.manifest(newer).warnings
    assert "names no ctest" in normalize(warning)


def test_only_the_newest_configure_of_an_index_keeps_the_file_api_reply(tmp_path: Path) -> None:
    """The reply on disk is the one the last generate wrote; the older configure gets none."""
    build_dir = fake_tree(tmp_path / "build")
    store = Store(tmp_path / "store")
    newer = "content/cmake-2026-12-01T00-00-06-0000.json"
    recording = record_index(
        store,
        build_dir,
        IndexSpec(
            hook="postGenerate",
            steps=(
                *sample_steps("configure", build_dir),
                *sample_steps("configure", build_dir, start_ms=START_MS + 5000, content=newer),
            ),
            targets=SAMPLE_TARGETS,
        ),
    )
    older_configure, newer_configure = recording.stored
    assert (older_configure.kind, newer_configure.kind) == ("configure", "configure")
    assert older_configure.key != newer_configure.key
    assert not (older_configure.path / "fileapi").exists()
    assert _target_names(newer_configure) == ["a", "b", "c"]


def test_a_second_build_that_starts_in_the_same_millisecond_gets_a_suffix(tmp_path: Path) -> None:
    """The name of the folder is taken, so the second gets ``-2``."""
    build_dir = fake_tree(tmp_path / "build")
    store = Store(tmp_path / "store")
    for _ in range(2):
        record_index(
            store,
            build_dir,
            IndexSpec(hook="postCMakeBuild", steps=sample_steps("build", build_dir)),
        )
    assert [op.name for op in store.operations()] == [
        operation_name(START_MS),
        f"{operation_name(START_MS)}-2",
    ]


def test_a_configure_that_is_stored_already_is_kept_and_the_second_warns(tmp_path: Path) -> None:
    """One key has one configure; the first one stays."""
    build_dir = fake_tree(tmp_path / "build")
    store = Store(tmp_path / "store")
    spec = IndexSpec(hook="postGenerate", steps=sample_steps("configure", build_dir))
    record_index(store, build_dir, spec, labels=("first",))
    again = record_index(store, build_dir, spec, labels=("second",))
    assert again.stored == ()
    assert any("is stored already" in normalize(warning) for warning in again.warnings)
    (configure,) = store.operations()
    assert store.manifest(configure).labels == ("first",)


def test_referenced_files_are_copied_once_and_the_odd_ones_warn(tmp_path: Path) -> None:
    """Trace files keep their data-relative paths; a missing or outside one only warns."""
    build_dir = fake_tree(tmp_path / "build")
    data = build_dir / ".cmake" / "instrumentation" / "v1" / "data"
    (data / "compile-trace").mkdir(parents=True)
    (data / "compile-trace" / "a.c-1.json").write_text("{}")
    (tmp_path / "outside.json").write_text("{}")
    head, *steps = sample_steps("build", build_dir)
    traced = [
        replace(step, trace_file=trace)
        for step, trace in zip(
            steps[:4],
            (
                "compile-trace/a.c-1.json",
                "compile-trace/gone-1.json",
                str(tmp_path / "outside.json"),
                "../../../../../outside.json",
            ),
            strict=True,
        )
    ]
    recording = record_index(
        Store(tmp_path / "store"),
        build_dir,
        IndexSpec(hook="postCTest", steps=(head, *traced, *steps[4:])),
    )

    (build,) = recording.stored
    assert sorted(p.relative_to(build.path).as_posix() for p in build.path.rglob("*/*.json")) == [
        "compile-trace/a.c-1.json"
    ]
    expected = (
        "compile-trace/gone-1.json: referenced but missing",
        f"{tmp_path / 'outside.json'}: not inside the data directory",
        "../../../../../outside.json: not inside the data directory",
    )
    assert len(recording.warnings) == len(expected)
    for warning, part in zip(recording.warnings, expected, strict=True):
        assert part in normalize(warning)


def test_a_misnamed_content_file_gives_no_key(tmp_path: Path) -> None:
    """Without the name of a CMake content file there is no configure key to store under."""
    build_dir = fake_tree(tmp_path / "build")
    odd = sample_steps("build", build_dir, content="content/odd.json")
    recording = record_index(
        Store(tmp_path / "store"), build_dir, IndexSpec(hook="postCTest", steps=odd)
    )
    assert recording.stored == ()
    (warning,) = recording.warnings
    assert "'content/odd.json' is not the name of a CMake content file" in normalize(warning)


def test_an_unknown_role_is_stored_under_other_with_one_warning(tmp_path: Path) -> None:
    """The warning is in the manifest of the ``other`` operation and once in the recording."""
    build_dir = fake_tree(tmp_path / "build")
    (install,) = sample_steps("install", build_dir)
    store = Store(tmp_path / "store")
    recording = record_index(
        store,
        build_dir,
        IndexSpec(hook="postCMakeInstall", steps=(replace(install, role="cpack"),)),
    )
    (other,) = recording.stored
    assert other.kind == "other"
    (warning,) = recording.warnings
    assert "does not know: cpack" in normalize(warning)
    assert store.manifest(other).warnings == recording.warnings


@pytest.mark.parametrize(
    ("head", "members", "warned"),
    [
        ("build", (), True),
        ("build", ("compile", "link"), False),
        ("build", ("install",), True),
        ("cmakeBuild", (), False),
    ],
    ids=["plain-run-alone", "plain-run-with-steps", "plain-run-installing", "cmake-build-alone"],
)
def test_a_plain_build_run_without_steps_warns_that_they_may_be_lost(
    tmp_path: Path, head: str, members: tuple[str, ...], warned: bool
) -> None:
    """A ``build`` snippet with no step may have lost its steps to an earlier hook (row 22).

    ``cmake --build`` fires its own hook after its steps, so its head alone is a build
    with nothing to do.
    """
    build_dir = fake_tree(tmp_path / "build")
    first, step, *_ = sample_steps("build", build_dir)
    held = tuple(replace(step, role=role) for role in members)
    store = Store(tmp_path / "store")
    recording = record_index(
        store, build_dir, IndexSpec(hook="postCTest", steps=(replace(first, role=head), *held))
    )
    (build,) = recording.stored
    warnings = store.manifest(build).warnings
    lost = [w for w in warnings if "no compile, link or custom" in normalize(w)]
    assert len(lost) == int(warned)
    if warned:
        assert "docs/cmake-behaviors.md, row 22" in normalize(lost[0])
        assert lost[0] in recording.warnings


def test_an_unreadable_snippet_is_left_out_with_a_warning(tmp_path: Path) -> None:
    """A snippet without a start cannot be read; the rest of the index is stored."""
    build_dir = fake_tree(tmp_path / "build")
    head, *steps = sample_steps("build", build_dir)
    broken = replace(steps[0], extra={"timeStart": "soon"})
    recording = record_index(
        Store(tmp_path / "store"),
        build_dir,
        IndexSpec(hook="postCTest", steps=(head, broken, *steps[1:])),
    )
    (build,) = recording.stored
    assert len(build.snippet_paths()) == len(steps)
    (warning,) = recording.warnings
    assert "compile-001.json: not recorded, it cannot be read" in normalize(warning)


def test_a_snippet_that_is_not_utf8_is_left_out_with_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """It is one snippet that cannot be read, not a failed capture."""
    configure = {"role": "configure", "timeStart": START_MS, "duration": 1, "cmakeContent": CONTENT}
    index = _index(tmp_path / "build", ("configure-1.json", configure), ("odd-1.json", {}))
    (index.parent / "odd-1.json").write_bytes(b'{"role": "\xff"}')
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 0
    err = normalize(capsys.readouterr().err)
    assert "WARNING: postGenerate: odd-1.json: not recorded, it cannot be read" in err
    (stored,) = Store(store_dir).operations()
    assert [path.name for path in stored.snippet_paths()] == ["configure-1.json"]


def test_an_empty_index_records_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An index without snippets, as postCMakeWorkflow produces, leaves the store untouched."""
    index = tmp_path / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 2},
                "buildDir": str(tmp_path / "build"),
                "dataDir": str(tmp_path / "build" / ".cmake" / "instrumentation" / "v1" / "data"),
                "hook": "postCMakeWorkflow",
                "snippets": [],
            }
        ),
        encoding="utf-8",
    )
    assert main(["capture", str(index), "--store", str(tmp_path / "store")]) == 0
    assert not (tmp_path / "store").exists()
    said = normalize(capsys.readouterr().err)
    assert said == "longpole: postCMakeWorkflow: empty index, nothing recorded"


def _index(build: Path, *snippets: tuple[str, Mapping[str, object]], minor: int = 2) -> Path:
    """Write snippets and an index naming them into ``build``'s data directory."""
    data = build / ".cmake" / "instrumentation" / "v1" / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "content").mkdir(exist_ok=True)
    (data / CONTENT).write_text("{}", encoding="utf-8")
    for name, document in snippets:
        (data / name).write_text(json.dumps(document), encoding="utf-8")
    index = data / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": minor},
                "buildDir": str(build),
                "dataDir": str(data),
                "hook": "postGenerate",
                "snippets": [name for name, _ in snippets],
            }
        ),
        encoding="utf-8",
    )
    return index


def test_a_newer_data_version_is_stored_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Data the vendored schema does not know is copied anyway, byte for byte."""
    build = tmp_path / "build"
    snippet: dict[str, object] = {
        "version": {"major": 1, "minor": 3},
        "role": "configure",
        "command": "cmake -S . -B build",
        "workingDir": str(build),
        "result": 0,
        "timeStart": START_MS,
        "duration": 10,
        "cmakeContent": CONTENT,
        "fieldFromTheFuture": True,
    }
    index = _index(build, ("configure-1.json", snippet), minor=3)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 0
    assert "postGenerate: recorded" in normalize(capsys.readouterr().err)

    (configure,) = Store(store_dir).operations()
    (path,) = configure.snippet_paths()
    assert json.loads(path.read_text()) == snippet


def test_a_ctest_that_fails_is_a_warning_and_leaves_no_listing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a usable ctest the configure is still stored; the manifest says what is missing."""
    build = tmp_path / "build"
    failing = shutil.which("false")
    assert failing is not None
    configure = {"role": "configure", "timeStart": START_MS, "duration": 1, "cmakeContent": CONTENT}
    index = _index(build, ("configure-1.json", configure))
    (build / "CMakeCache.txt").write_text(f"CMAKE_CTEST_COMMAND:INTERNAL={failing}\n")
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 0
    err = normalize(capsys.readouterr().err)
    assert "WARNING: postGenerate: tests not listed: ctest --show-only failed" in err

    store = Store(store_dir)
    (stored,) = store.operations()
    (warning,) = store.manifest(stored).warnings
    assert "ctest --show-only failed" in normalize(warning)
    assert not (stored.path / "ctest.json").exists()


def test_a_missing_snippet_stores_nothing_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The callback exits 1 and names the file; nothing is left in the store."""
    configure = {"role": "configure", "timeStart": START_MS, "duration": 1, "cmakeContent": CONTENT}
    index = _index(tmp_path / "build", ("configure-1.json", configure))
    document = json.loads(index.read_text())
    document["snippets"].append("ghost-1.json")
    index.write_text(json.dumps(document))
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 1
    assert "ghost-1.json" in normalize(capsys.readouterr().err)
    assert not store_dir.exists()


def test_a_content_file_that_is_gone_is_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CMake deletes the content files of older configures; the build is stored without it."""
    gone = "content/cmake-2026-11-30T00-00-00-0000.json"
    build = {"role": "cmakeBuild", "timeStart": START_MS, "duration": 1, "cmakeContent": gone}
    index = _index(tmp_path / "build", ("cmakeBuild-1.json", build))
    assert main(["capture", str(index), "--store", str(tmp_path / "store")]) == 0
    assert f"WARNING: postGenerate: {gone}: referenced but missing" in normalize(
        capsys.readouterr().err
    )
    store = Store(tmp_path / "store")
    (stored,) = store.operations()
    (warning,) = store.manifest(stored).warnings
    assert f"{gone}: referenced but missing" in normalize(warning)
    assert not (stored.key_dir / "content").exists()


def test_a_snippet_name_outside_the_data_directory_is_refused(tmp_path: Path) -> None:
    """The index's snippet list gets the same check as the files the snippets name."""
    (tmp_path / "outside.json").write_text("{}")
    for name in ("../outside.json", str(tmp_path / "outside.json")):
        index = _index(tmp_path / "build")
        document = json.loads(index.read_text())
        document["snippets"] = [name]
        index.write_text(json.dumps(document))
        assert main(["capture", str(index), "--store", str(tmp_path / "store")]) == 1
    assert not (tmp_path / "store").exists()
