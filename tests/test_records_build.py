"""The run of what real CMake builds recorded."""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from longpole import database, records
from longpole.cli import main
from longpole.paths import RootedPath
from longpole.run import Run
from longpole.store import Store
from tests.conftest import make_project
from tests.support.captures import all_operations
from tests.support.cmake import CMakeProject, recording_options
from tests.support.database import rows
from tests.support.text import normalize
from tests.support.tools import require_tool


def _records(store: Path) -> Run:
    where = Store(store)
    return records.load(where, where.find_build("latest"))


@pytest.mark.cmake
def test_each_compile_command_has_its_trace(
    tmp_path: Path, cmake_binary: Path, cmake_version: tuple[int, int, int]
) -> None:
    if cmake_version[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_binary)
    store = tmp_path / "store"
    # GCC, the default compiler on Linux, fails the configure on -ftime-trace.
    clang = require_tool("clang")
    project.configure(
        *recording_options(store), f"-DCMAKE_C_COMPILER={clang}", "-DCMAKE_C_FLAGS=-ftime-trace"
    )
    project.build()

    run = _records(store)
    (build,) = all_operations(Store(store), ("build",))
    compiles = [c for c in run.commands if c.role == "compile"]
    assert len(compiles) == 3
    traces = set((build.path / "compile-trace").glob("*.json"))
    assert len(traces) == 3
    assert {c.trace for c in compiles} == traces
    assert not [c for c in run.commands if c.role != "compile" and c.trace is not None]
    assert not [w for w in run.warnings if "trace file" in normalize(w)]


@pytest.mark.cmake
def test_a_ctest_listing_does_not_replace_the_test_run(tmp_path: Path, cmake_binary: Path) -> None:
    project = make_project("workflow", tmp_path, cmake_binary)
    store = tmp_path / "store"
    project.configure(*recording_options(store))
    project.build()
    project.run_ctest()
    project.run_ctest("-N")

    (ran,) = all_operations(Store(store), ("test",))
    run = _records(store)
    assert [s.operation for s in run.sessions if s.kind == "test"] == [ran.id]
    assert run.warnings == ()


@pytest.mark.cmake
def test_a_test_run_of_another_configuration_is_not_tied_to_the_listing(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """The Debug build is the latest, so its window holds the Release test run."""
    require_tool("ninja")
    project = make_project("workflow", tmp_path, cmake_binary, "Ninja Multi-Config")
    store = tmp_path / "store"
    project.configure(*recording_options(store))
    project.build("--config", "Release")
    project.build("--config", "Debug")
    project.run_ctest("-C", "Release")

    report = tmp_path / "report.db"
    assert main(["report", str(store), "--output", str(report)]) == 0
    with closing(database.open_read_only(report)) as conn:
        assert list(rows(conn, "SELECT config FROM tests")) == [("Debug",)]
        assert list(
            rows(
                conn,
                "SELECT a.test_id, a.outcome, c.config FROM actions a"
                " JOIN commands c ON c.action_id = a.node_id WHERE a.kind = 'test'",
            )
        ) == [(None, "executed", "Release")]
        assert (
            list(
                rows(
                    conn,
                    "SELECT e.type FROM edges e JOIN nodes n ON n.id IN (e.source_id, e.target_id)"
                    " WHERE n.key = 'test:hello_runs'",
                )
            )
            == []
        )
        ((warning,),) = rows(conn, "SELECT text FROM warnings")
    assert "test hello_runs ran in configuration Release but is listed for Debug" in str(warning)


@pytest.mark.cmake
def test_the_configuration_that_ctest_names_is_matched_in_any_case(
    tmp_path: Path, cmake_binary: Path
) -> None:
    require_tool("ninja")
    project = make_project("workflow", tmp_path, cmake_binary, "Ninja Multi-Config")
    store = tmp_path / "store"
    project.configure(*recording_options(store))
    project.build("--config", "Release")
    project.build("--config", "Release")  # nothing to do, so only ctest names the configuration
    project.run_ctest("-C", "release")

    run = _records(store)
    program = RootedPath(root="build", path="Release/hello")
    (hello,) = [t for t in run.targets.nodes if t.name == "hello"]
    assert hello.artifacts == (program,)
    (test,) = run.tests
    assert test.program == program
    assert run.warnings == ()


@pytest.mark.cmake
def test_an_empty_listing_of_another_configuration_does_not_hide_the_tests(
    tmp_path: Path, cmake_binary: Path
) -> None:
    require_tool("ninja")
    project = make_project("workflow", tmp_path, cmake_binary, "Ninja Multi-Config")
    lists = project.source_dir / "CMakeLists.txt"
    text = lists.read_text("utf-8")
    lists.write_text(
        text.replace("NAME hello_runs", "NAME hello_runs CONFIGURATIONS Debug"), encoding="utf-8"
    )
    store_dir = tmp_path / "store"
    project.configure(*recording_options(store_dir))
    project.build("--config", "Debug")
    project.build("--config", "Release")
    source = project.source_dir / "hello.c"
    source.write_text(source.read_text(encoding="utf-8") + "\n/* changed */\n", encoding="utf-8")
    project.run_build_tool()  # Debug, the first configuration
    project.waited_snippet("build")
    project.run_ctest("-C", "Debug")

    store = Store(store_dir)
    (configure,) = all_operations(store, ("configure",))
    assert not (configure.path / "ctest.json").exists()
    _, release, plain = all_operations(store, ("build",))
    assert json.loads((release.path / "ctest.json").read_text("utf-8"))["tests"] == []
    (test,) = records.load(store, plain).tests
    assert test.program == RootedPath(root="build", path="Debug/hello")


@pytest.mark.cmake
def test_the_build_type_lists_the_tests_when_no_snippet_names_it(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Neither the configure's snippets nor those of a build with nothing to do name one."""
    project = make_project("workflow", tmp_path, cmake_binary)
    lists = project.source_dir / "CMakeLists.txt"
    text = lists.read_text("utf-8")
    lists.write_text(
        text.replace("NAME hello_runs", "NAME hello_runs CONFIGURATIONS Release"), encoding="utf-8"
    )
    store_dir = tmp_path / "store"
    project.configure(*recording_options(store_dir), "-DCMAKE_BUILD_TYPE=Release")
    project.build()
    project.build()

    configure, _, again = all_operations(Store(store_dir))
    for operation in (configure, again):
        listing = json.loads((operation.path / "ctest.json").read_text("utf-8"))
        assert [test["name"] for test in listing["tests"]] == ["hello_runs"]


def _built(project: CMakeProject, store: Path) -> Run:
    project.configure(*recording_options(store))
    project.build()
    return _records(store)


def _classified(run: Run) -> tuple[RootedPath, RootedPath, RootedPath]:
    """Where the CMakeLists of ``hello`` is, its executable and its source."""
    (hello,) = [t for t in run.targets.nodes if t.name == "hello"]
    (source,) = [s for s in hello.sources if s.language]
    return hello.defined_at[0].file, hello.artifacts[0], source.path


@pytest.mark.cmake
def test_a_project_given_by_a_symlinked_path_gets_the_same_paths(
    tmp_path: Path, cmake_binary: Path
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    project = make_project("workflow", real, cmake_binary)
    (tmp_path / "link").symlink_to(real)
    linked = replace(
        project, source_dir=tmp_path / "link" / "source", build_dir=tmp_path / "link" / "build"
    )
    run = _built(linked, tmp_path / "store")
    assert run.warnings == ()
    assert _classified(run) == (
        RootedPath(root="source", path="CMakeLists.txt"),
        RootedPath(root="build", path="hello"),
        RootedPath(root="source", path="hello.c"),
    )
    compile_dirs = {c.working_dir for c in run.commands if c.role == "compile"}
    assert compile_dirs == {RootedPath(root="build", path=".")}


@pytest.mark.cmake
def test_a_build_directory_inside_the_source_tree_is_build(
    tmp_path: Path, cmake_binary: Path
) -> None:
    project = make_project("workflow", tmp_path, cmake_binary)
    inside = replace(project, build_dir=project.source_dir / "build")
    run = _built(inside, tmp_path / "store")
    assert _classified(run) == (
        RootedPath(root="source", path="CMakeLists.txt"),
        RootedPath(root="build", path="hello"),
        RootedPath(root="source", path="hello.c"),
    )
