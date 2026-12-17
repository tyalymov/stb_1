"""``longpole assemble`` over captures of real CMake builds."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.paths import RootedPath
from longpole.run import read_run
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.schemas import schema_errors


@pytest.mark.cmake
@pytest.mark.slow
def test_a_full_pass_of_the_workflow_fixture_becomes_one_run(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Configure, build, test and install give four sessions, the target and its test."""
    project = make_project("workflow", tmp_path, cmake_on_path)
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build()
    project.run_ctest()
    project.install(tmp_path / "prefix")
    capsys.readouterr()

    assert main(["assemble", "--store", str(store)]) == 0
    run_id = capsys.readouterr().out.strip()
    path = store / "runs" / run_id / "run.json"
    assert schema_errors(json.loads(path.read_text())) == []

    run = read_run(path.parent)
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
    assert any(a.kind == "cmake-content" for a in run.attachments)


@pytest.mark.cmake
@pytest.mark.slow
def test_compile_traces_become_attachments_of_their_compile_commands(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With -ftime-trace each trace file is attached to the compile command that wrote it."""
    if cmake_version_of(cmake_on_path)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_on_path)
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    configured = project.configure("-DCMAKE_C_FLAGS=-ftime-trace")
    if "Clang" not in configured.stdout:
        pytest.skip("-ftime-trace is a Clang flag")
    project.build()
    capsys.readouterr()

    assert main(["assemble", "--store", str(store)]) == 0
    run = read_run(store / "runs" / capsys.readouterr().out.strip())
    traces = [a for a in run.attachments if a.kind == "cmake-compile-trace"]
    assert len(traces) == 3
    compile_ids = {c.id for c in run.commands if c.role == "compile"}
    assert {a.command for a in traces} == compile_ids
    assert all((store / a.path).is_file() for a in traces)


@pytest.mark.cmake
@pytest.mark.slow
def test_a_ctest_listing_does_not_replace_the_test_run(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``ctest -N`` after the real run is flagged by CMake's showOnly and left out."""
    project = make_project("workflow", tmp_path, cmake_on_path)
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build()
    project.run_ctest()
    project.run_ctest("-N")
    capsys.readouterr()

    summaries = [s for s in Store(store).summaries() if s.hook == "postCTest"]
    assert [s.show_only for s in summaries] == [False, True]
    assert main(["assemble", "--store", str(store)]) == 0
    run = read_run(store / "runs" / capsys.readouterr().out.strip())
    assert [s.capture for s in run.sessions if s.kind == "test"] == [summaries[0].capture_id]
    assert run.warnings == ()
