"""The run of what real CMake builds recorded."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from longpole.assemble import assemble_run, select_pass
from longpole.cli import main
from longpole.paths import RootedPath
from longpole.plugins import core_cmake
from longpole.run import Run
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject


def _records(store: Path, repo_root: Path | None = None) -> Run:
    """The run ``analyze`` would read for the newest build of the store."""
    where = Store(store)
    return assemble_run(
        where, select_pass(where, "latest"), (core_cmake.PLUGIN,), repo_root=repo_root
    )


@pytest.mark.cmake
@pytest.mark.slow
def test_a_full_pass_of_the_workflow_fixture_becomes_one_run(
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """Configure, build, test and install give four sessions, the target and its test."""
    project = make_project("workflow", tmp_path, cmake_on_path)
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build()
    project.run_ctest()
    project.install(tmp_path / "prefix")

    run = _records(store)
    assert [s.kind for s in run.sessions] == ["configure", "build", "test", "install"]
    assert run.warnings == ()
    assert {c.session for c in run.commands} == {"configure", "build", "test", "install"}
    (hello,) = [t for t in run.targets.nodes if t.name == "hello"]
    assert (hello.defined_at[0].file.root, hello.defined_at[0].file.path) == (
        "source",
        "CMakeLists.txt",
    )
    assert (hello.defined_at[0].line, hello.defined_at[0].command) == (8, "add_executable")
    (test,) = run.tests
    assert test.name == "hello_runs"
    assert test.program == hello.artifacts[0]
    assert test.program == RootedPath(root="build", path="hello")


@pytest.mark.cmake
@pytest.mark.slow
def test_each_compile_command_has_its_trace(tmp_path: Path, cmake_on_path: Path) -> None:
    """With -ftime-trace each compile command points at its trace file in its operation."""
    if cmake_version_of(cmake_on_path)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_on_path)
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    configured = project.configure("-DCMAKE_C_FLAGS=-ftime-trace")
    if "Clang" not in configured.stdout:
        pytest.skip("-ftime-trace is a Clang flag")
    project.build()

    run = _records(store)
    (build,) = Store(store).operations(("build",))
    compiles = [c for c in run.commands if c.role == "compile"]
    assert len(compiles) == 3
    assert all(c.trace is not None and c.trace.is_file() for c in compiles)
    assert all(c.trace is not None and c.trace.is_relative_to(build.path) for c in compiles)
    assert len({c.trace for c in compiles}) == 3
    assert not [c for c in run.commands if c.role != "compile" and c.trace is not None]
    assert not [w for w in run.warnings if "trace file" in w]


@pytest.mark.cmake
@pytest.mark.slow
def test_a_ctest_listing_does_not_replace_the_test_run(tmp_path: Path, cmake_on_path: Path) -> None:
    """``ctest -N`` after the real run is flagged by CMake's showOnly and left out."""
    project = make_project("workflow", tmp_path, cmake_on_path)
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build()
    project.run_ctest()
    project.run_ctest("-N")

    ran, listed = Store(store).operations(("test",))
    run = _records(store)
    assert [s.capture for s in run.sessions if s.kind == "test"] == [ran.id]
    assert listed.id not in [s.capture for s in run.sessions]
    assert run.warnings == ()


def _assembled(project: CMakeProject, store: Path, repo_root: Path | None = None) -> Run:
    """Enable, configure and build ``project`` and read the run of the build."""
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build()
    return _records(store, repo_root)


def _classified(run: Run) -> tuple[RootedPath, RootedPath, RootedPath]:
    """Where the CMakeLists of ``hello`` is, its executable and its source."""
    (hello,) = [t for t in run.targets.nodes if t.name == "hello"]
    (source,) = [s for s in hello.sources if s.language]
    return hello.defined_at[0].file, hello.artifacts[0], source.path


@pytest.mark.cmake
@pytest.mark.slow
def test_a_project_given_by_a_symlinked_path_gets_the_same_paths(
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """-S and -B spelled through a symlink classify like the real directories."""
    real = tmp_path / "real"
    real.mkdir()
    project = make_project("workflow", real, cmake_on_path)
    (tmp_path / "link").symlink_to(real)
    linked = replace(
        project, source_dir=tmp_path / "link" / "source", build_dir=tmp_path / "link" / "build"
    )
    run = _assembled(linked, tmp_path / "store")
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
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """The longest root wins: files of ``<source>/build`` are build, the rest source."""
    project = make_project("workflow", tmp_path, cmake_on_path)
    inside = replace(project, build_dir=project.source_dir / "build")
    run = _assembled(inside, tmp_path / "store")
    assert _classified(run) == (
        RootedPath(root="source", path="CMakeLists.txt"),
        RootedPath(root="build", path="hello"),
        RootedPath(root="source", path="hello.c"),
    )


@pytest.mark.cmake
@pytest.mark.slow
def test_repo_root_moves_source_paths_of_a_real_build(tmp_path: Path, cmake_on_path: Path) -> None:
    """With a repo root above the project, source paths gain the project's directory name."""
    project = make_project("workflow", tmp_path, cmake_on_path)
    run = _assembled(project, tmp_path / "store", tmp_path)
    assert run.run.source_root == str(tmp_path.resolve())
    assert _classified(run) == (
        RootedPath(root="source", path="source/CMakeLists.txt"),
        RootedPath(root="build", path="hello"),
        RootedPath(root="source", path="source/hello.c"),
    )
