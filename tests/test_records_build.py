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
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject, clang_with_traces, recording_options
from tests.support.database import rows
from tests.support.text import normalize
from tests.support.tools import require_tool


def _records(store: Path) -> Run:
    where = Store(store)
    return records.load(where, where.find_build("latest"))


@pytest.mark.cmake
@pytest.mark.slow
def test_each_compile_command_has_its_trace(tmp_path: Path, cmake_binary: Path) -> None:
    if cmake_version_of(cmake_binary)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_binary)
    store = tmp_path / "store"
    project.configure(*recording_options(store), *clang_with_traces())
    project.build()

    run = _records(store)
    (build,) = Store(store).operations(("build",))
    compiles = [c for c in run.commands if c.role == "compile"]
    assert len(compiles) == 3
    assert all(c.trace is not None and c.trace.is_file() for c in compiles)
    assert all(c.trace is not None and c.trace.is_relative_to(build.path) for c in compiles)
    assert len({c.trace for c in compiles}) == 3
    assert not [c for c in run.commands if c.role != "compile" and c.trace is not None]
    assert not [w for w in run.warnings if "trace file" in normalize(w)]


@pytest.mark.cmake
@pytest.mark.slow
def test_a_ctest_listing_does_not_replace_the_test_run(tmp_path: Path, cmake_binary: Path) -> None:
    project = make_project("workflow", tmp_path, cmake_binary)
    store = tmp_path / "store"
    project.configure(*recording_options(store))
    project.build()
    project.run_ctest()
    project.run_ctest("-N")

    ran, listed = Store(store).operations(("test",))
    run = _records(store)
    assert [s.operation for s in run.sessions if s.kind == "test"] == [ran.id]
    assert listed.id not in [s.operation for s in run.sessions]
    assert run.warnings == ()


@pytest.mark.cmake
@pytest.mark.slow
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
@pytest.mark.slow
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
    _, release, plain = store.operations(("build",))
    assert json.loads((release.path / "ctest.json").read_text("utf-8"))["tests"] == []
    (test,) = records.load(store, plain).tests
    assert test.program == RootedPath(root="build", path="Debug/hello")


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
@pytest.mark.slow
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
@pytest.mark.slow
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
