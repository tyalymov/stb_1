"""`longpole cmake-module` and the protocol check `capture` makes for a CMake module."""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.cmake import fileapi
from longpole.cmake.tooling import data_version_for_line
from longpole.commands.cmake_module import MODULE_PROTOCOL, module_text
from longpole.commands.enable import HOOKS, query_options
from longpole.plugins import core_cmake
from longpole.store import Store
from tests.conftest import make_project
from tests.support.cmake import CMakeProject

LONGPOLE = Path(sys.executable).with_name("longpole")
"""The script of the environment the tests run in, so no test depends on PATH."""

NO_QUERY = "no .cmake/instrumentation/v1/query/generated and no .cmake/api"


def test_cmake_module_prints_the_packaged_text(capsys: pytest.CaptureFixture[str]) -> None:
    """The command prints the file that ships in the wheel, unchanged."""
    assert main(["cmake-module"]) == 0
    assert capsys.readouterr().out == module_text()


def test_module_text_holds_the_protocol_the_command_reports() -> None:
    """The module compares its own literal with `--protocol`; the two cannot drift apart."""
    assert f"set(protocol {MODULE_PROTOCOL})\n" in module_text()


def test_protocol_flag_prints_the_number_alone(capsys: pytest.CaptureFixture[str]) -> None:
    """The module compares this line with its own number, so it holds nothing else."""
    assert main(["cmake-module", "--protocol"]) == 0
    assert capsys.readouterr().out == f"{MODULE_PROTOCOL}\n"


def test_capture_from_a_module_of_another_protocol_stores_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refusal comes before the index is read, and names the command that writes the module."""
    store = tmp_path / "store"
    index = tmp_path / "missing-index.json"
    other = MODULE_PROTOCOL + 1

    code = main(["capture", str(index), "--store", str(store), "--module-protocol", str(other)])

    err = capsys.readouterr().err
    assert code == 1
    assert f"module protocol {other} in the callback" in err
    assert "longpole cmake-module > cmake/longpole.cmake" in err
    assert not store.exists()


@pytest.fixture
def module_project(tmp_path: Path, cmake_binary: Path) -> CMakeProject:
    """The ``module`` fixture with the module written into it the way a user does."""
    project = make_project("module", tmp_path, cmake_binary)
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    (cmake_dir / "longpole.cmake").write_text(module_text(), encoding="utf-8")
    return project


def _configure(project: CMakeProject, *args: str) -> str:
    """Configure with the venv's longpole and return everything CMake said."""
    result = subprocess.run(
        [
            str(project.cmake),
            "-S",
            str(project.source_dir),
            "-B",
            str(project.build_dir),
            "-G",
            project.generator,
            f"-DLONGPOLE_EXECUTABLE={LONGPOLE}",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout + result.stderr


def _stub(directory: Path, body: str) -> Path:
    """A program that stands in for longpole and answers the protocol query with ``body``."""
    path = directory / "longpole"
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.mark.cmake
@pytest.mark.slow
def test_module_registers_the_query_and_the_build_is_recorded(
    module_project: CMakeProject, cmake_version: tuple[int, int, int]
) -> None:
    """One include line records the configure and the build into the store, labels intact."""
    said = _configure(module_project, "-DLONGPOLE_LABELS=sha:1;ci:a b")
    assert "longpole: recording into" in said

    queries = sorted((module_project.instrumentation_dir / "query" / "generated").glob("*.json"))
    assert len(queries) == 1
    query = json.loads(queries[0].read_text("utf-8"))
    data_version = data_version_for_line(cmake_version)
    assert data_version is not None
    # CMake writes the hooks and options back in its own order.
    assert sorted(query["hooks"]) == sorted(HOOKS)
    assert sorted(query["options"]) == sorted(query_options(data_version))
    assert query["version"] == {"major": data_version.major, "minor": data_version.minor}
    callback: str = query["callbacks"][0]
    assert callback.startswith(f"{LONGPOLE} capture --module-protocol {MODULE_PROTOCOL} ")
    assert '--label "ci:a b"' in callback

    module_project.build()
    store = Store(module_project.build_dir / ".longpole")
    summaries = store.summaries()
    assert [summary.hook for summary in summaries] == ["postGenerate", "postCMakeBuild"]
    assert {summary.labels for summary in summaries} == {("sha:1", "ci:a b")}
    raw = store.resolve(summaries[0].capture_id) / "raw" / "core.cmake"
    assert fileapi.read_reply(core_cmake.reply_dir(raw)) is not None


def _disabled(project: CMakeProject, *args: str) -> str:
    """Configure with the module unable to record; assert nothing was registered."""
    said = _configure(project, *args)
    assert not (project.instrumentation_dir / "query" / "generated").exists(), NO_QUERY
    assert not (project.build_dir / ".cmake" / "api").exists(), NO_QUERY
    return said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_does_nothing_when_switched_off(module_project: CMakeProject) -> None:
    """`-DLONGPOLE=OFF` is a status line, not a warning."""
    assert "longpole: off" in _disabled(module_project, "-DLONGPOLE=OFF")


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_when_longpole_is_not_on_the_path(
    module_project: CMakeProject,
) -> None:
    """With find_program failing every time, the module says what to set."""
    ninja = shutil.which("ninja")
    if ninja is None:
        pytest.skip("ninja not on PATH")
    # These switches also hide the build tool from CMake, so it is named.
    said = _disabled(
        module_project,
        "-DCMAKE_FIND_USE_SYSTEM_ENVIRONMENT_PATH=OFF",
        "-DCMAKE_FIND_USE_CMAKE_SYSTEM_PATH=OFF",
        f"-DCMAKE_MAKE_PROGRAM={ninja}",
        "-DLONGPOLE_EXECUTABLE=",
    )
    # CMake wraps a long warning, so only the start of the line is matched.
    assert "longpole: disabled: longpole not found" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_about_a_longpole_that_is_gone(module_project: CMakeProject) -> None:
    """A cached path that no longer exists counts as not found."""
    said = _disabled(module_project, "-DLONGPOLE_EXECUTABLE=/nonexistent/longpole")
    assert "longpole: disabled: longpole not found" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_about_a_longpole_of_another_protocol(
    module_project: CMakeProject, tmp_path: Path
) -> None:
    """A longpole that speaks another protocol is named, with the command that fixes the module."""
    stub = _stub(tmp_path, "echo 999")
    said = _disabled(module_project, f"-DLONGPOLE_EXECUTABLE={stub}")
    assert "speaks module protocol 999" in said
    assert "longpole cmake-module >" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_about_a_longpole_without_the_protocol_query(
    module_project: CMakeProject, tmp_path: Path
) -> None:
    """A longpole that fails the protocol query is too old for the module."""
    stub = _stub(tmp_path, "exit 2")
    assert "too old" in _disabled(module_project, f"-DLONGPOLE_EXECUTABLE={stub}")


@pytest.mark.cmake
@pytest.mark.slow
def test_module_refuses_a_quote_it_cannot_pass_to_the_callback(
    module_project: CMakeProject,
) -> None:
    """CMake does not escape a quote in the callback line, so the module does not try."""
    assert "has a quote in it" in _disabled(module_project, '-DLONGPOLE_LABELS=a"b')


@pytest.mark.cmake
@pytest.mark.slow
def test_module_steps_aside_when_enable_records_the_tree(
    module_project: CMakeProject, cmake_on_path: Path
) -> None:
    """Both at once would store every hook twice."""
    build = module_project.build_dir
    assert main(["enable", str(build), "--store", str(build / ".longpole")]) == 0
    said = _configure(module_project)
    assert "records this tree already" in said
    assert not (module_project.instrumentation_dir / "query" / "generated").exists()


@pytest.mark.cmake
@pytest.mark.slow
def test_module_says_so_when_the_generator_records_no_steps(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Xcode builds do not go through the launcher, so the module warns and registers nothing."""
    if subprocess.run(["xcodebuild", "-version"], capture_output=True).returncode != 0:
        pytest.skip("Xcode is not installed")
    project = make_project("module", tmp_path, cmake_binary, "Xcode")
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    (cmake_dir / "longpole.cmake").write_text(module_text(), encoding="utf-8")
    assert "records no build steps" in _disabled(project)
