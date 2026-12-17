"""`longpole cmake-module` and the protocol check `capture` makes for a CMake module."""

from __future__ import annotations

import json
import os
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
    assert "write the module again with 'longpole cmake-module'" in err
    assert not store.exists()


def test_protocol_query_checks_the_capture_masks(capsys: pytest.CaptureFixture[str]) -> None:
    """The module passes its masks here at configure, so a bad one is said once."""
    assert main(["cmake-module", "--protocol", "--plugins=core.*"]) == 0
    assert capsys.readouterr().out == f"{MODULE_PROTOCOL}\n"

    assert main(["cmake-module", "--protocol", "--plugins=nothing.*"]) == 1
    assert "selects no capture plugin" in capsys.readouterr().err


def test_capture_from_a_module_of_this_protocol_stores_the_capture(tmp_path: Path) -> None:
    """The check passes the matching protocol on to the usual capture."""
    build = tmp_path / "build"
    data = build / ".cmake" / "instrumentation" / "v1" / "data"
    data.mkdir(parents=True)
    (data / "snippet.json").write_text("{}", encoding="utf-8")
    index = data / "index.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 0},
                "buildDir": str(build),
                "dataDir": str(data),
                "hook": "postCMakeBuild",
                "snippets": ["snippet.json"],
            }
        ),
        encoding="utf-8",
    )
    store = tmp_path / "store"

    args = ["capture", str(index), "--store", str(store), "--module-protocol", str(MODULE_PROTOCOL)]
    assert main(args) == 0
    assert [summary.hook for summary in Store(store).summaries()] == ["postCMakeBuild"]


@pytest.fixture
def module_project(tmp_path: Path, cmake_binary: Path) -> CMakeProject:
    """The ``module`` fixture with the module written into it the way a user does."""
    project = make_project("module", tmp_path, cmake_binary)
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    (cmake_dir / "longpole.cmake").write_text(module_text(), encoding="utf-8")
    return project


def _configure(
    project: CMakeProject,
    *args: str,
    executable: Path | None = LONGPOLE,
    path_first: Path | None = None,
) -> str:
    """Configure and return everything CMake said.

    By default the venv's longpole is named on the command line; ``executable=None``
    leaves it to the cache and to PATH, with ``path_first`` put at the front of PATH.
    """
    env = dict(os.environ)
    if path_first is not None:
        env["PATH"] = f"{path_first}{os.pathsep}{env.get('PATH', '')}"
    result = subprocess.run(
        [
            str(project.cmake),
            "-S",
            str(project.source_dir),
            "-B",
            str(project.build_dir),
            "-G",
            project.generator,
            *([f"-DLONGPOLE_EXECUTABLE={executable}"] if executable is not None else []),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return result.stdout + result.stderr


def _callback(project: CMakeProject) -> str:
    """The one callback the module registered, as CMake wrote it into the generated query."""
    queries = sorted((project.instrumentation_dir / "query" / "generated").glob("*.json"))
    assert len(queries) == 1
    (callback,) = json.loads(queries[0].read_text("utf-8"))["callbacks"]
    return str(callback)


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
    assert '--label=sha:1 "--label=ci:a b"' in callback

    module_project.build()
    store = Store(module_project.build_dir / ".longpole")
    summaries = store.summaries()
    assert [summary.hook for summary in summaries] == ["postGenerate", "postCMakeBuild"]
    assert {summary.labels for summary in summaries} == {("sha:1", "ci:a b")}
    raw = store.resolve(summaries[0].capture_id) / "raw" / "core.cmake"
    assert fileapi.read_reply(core_cmake.reply_dir(raw)) is not None


def _disabled(project: CMakeProject, *args: str, executable: Path | None = LONGPOLE) -> str:
    """Configure with the module unable to record; assert nothing was registered."""
    said = _configure(project, *args, executable=executable)
    assert not (project.instrumentation_dir / "query" / "generated").exists(), NO_QUERY
    assert not (project.build_dir / ".cmake" / "api").exists(), NO_QUERY
    return said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_does_nothing_when_switched_off(module_project: CMakeProject) -> None:
    """`-DLONGPOLE=OFF` is a status line, not a warning."""
    assert "longpole: off" in _disabled(module_project, "-DLONGPOLE=OFF")


def _without_longpole(project: CMakeProject, *args: str) -> str:
    """Configure with find_program unable to see any longpole; assert nothing was registered."""
    ninja = shutil.which("ninja")
    if ninja is None:
        pytest.skip("ninja not on PATH")
    # These switches also hide the build tool from CMake, so it is named.
    return _disabled(
        project,
        "-DCMAKE_FIND_USE_SYSTEM_ENVIRONMENT_PATH=OFF",
        "-DCMAKE_FIND_USE_CMAKE_SYSTEM_PATH=OFF",
        f"-DCMAKE_MAKE_PROGRAM={ninja}",
        *args,
        executable=None,
    )


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_when_longpole_is_not_on_the_path(
    module_project: CMakeProject,
) -> None:
    """With find_program failing every time, the module says what to set."""
    # CMake wraps a long warning, so only the start of the line is matched.
    assert "longpole: disabled: longpole not found" in _without_longpole(module_project)


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_about_a_longpole_that_is_gone(module_project: CMakeProject) -> None:
    """A cached path that no longer exists is dropped and searched for again, and not found."""
    said = _without_longpole(module_project, "-DLONGPOLE_EXECUTABLE=/nonexistent/longpole")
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
    """A longpole that fails the protocol query is named with its exit status and its complaint."""
    stub = _stub(tmp_path, "echo 'no such command' >&2; exit 2")
    said = _disabled(module_project, f"-DLONGPOLE_EXECUTABLE={stub}")
    assert "failed (2): no such command" in said


@pytest.mark.cmake
@pytest.mark.slow
@pytest.mark.parametrize(
    "bad", ['a"b', "a\\b", "a\tb", "a\nb"], ids=["quote", "backslash", "tab", "newline"]
)
def test_module_refuses_a_label_it_cannot_pass_to_the_callback(
    module_project: CMakeProject, bad: str
) -> None:
    """CMake does not escape these in the callback line, so the module does not try."""
    said = _disabled(module_project, f"-DLONGPOLE_LABELS=ok;{bad}")
    assert "cannot go into the callback" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_refuses_masks_that_could_never_record(module_project: CMakeProject) -> None:
    """The probe validates the masks at configure; the reason is in the warning."""
    said = _disabled(module_project, "-DLONGPOLE_PLUGINS=nothing.*")
    assert "selects no capture plugin" in " ".join(said.split())  # CMake wraps the line


@pytest.mark.cmake
@pytest.mark.slow
def test_module_skips_empty_labels_and_keeps_a_label_that_starts_with_a_dash(
    module_project: CMakeProject,
) -> None:
    """`a;;b` is two labels, and `-x` is a value, not an option."""
    _configure(module_project, "-DLONGPOLE_LABELS=a;;-x;b")
    callback = _callback(module_project)
    assert callback.count("--label") == 3
    assert "--label=-x" in callback

    module_project.build()
    store = Store(module_project.build_dir / ".longpole")
    assert {summary.labels for summary in store.summaries()} == {("a", "-x", "b")}


@pytest.mark.cmake
@pytest.mark.slow
@pytest.mark.parametrize("value", ["relative/store", ""], ids=["relative", "empty"])
def test_module_resolves_the_store_against_the_build_directory(
    module_project: CMakeProject, value: str
) -> None:
    """A relative path or an empty value lands under the build directory, never in the cwd."""
    _configure(module_project, f"-DLONGPOLE_STORE={value}")
    wanted = module_project.build_dir / (value or ".longpole")
    assert f"--store {wanted} " in _callback(module_project)


@pytest.mark.cmake
@pytest.mark.slow
def test_module_finds_a_longpole_that_moved(module_project: CMakeProject, tmp_path: Path) -> None:
    """The cached path is dropped when the program is gone, and PATH is searched again."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    stub = _stub(old, "echo 1")
    assert "recording into" in _configure(module_project, executable=stub)

    stub.rename(new / "longpole")
    said = _configure(module_project, executable=None, path_first=new)
    assert "recording into" in said
    assert _callback(module_project).startswith(str(new / "longpole"))


@pytest.mark.cmake
@pytest.mark.slow
def test_module_records_with_spaces_in_the_executable_and_the_store(
    module_project: CMakeProject, tmp_path: Path
) -> None:
    """Both go into the callback quoted by CMake, and the capture lands where it was told."""
    home = tmp_path / "a b"
    home.mkdir()
    wrapper = _stub(home, f'exec "{LONGPOLE}" "$@"')
    store = tmp_path / "s t" / "store"

    _configure(module_project, f"-DLONGPOLE_STORE={store}", executable=wrapper)
    module_project.build()
    assert [s.hook for s in Store(store).summaries()] == ["postGenerate", "postCMakeBuild"]


def _write_copy(source: Path) -> None:
    """Write the module into ``source``/cmake and include it, as a project does."""
    (source / "cmake").mkdir(exist_ok=True)
    (source / "cmake" / "longpole.cmake").write_text(module_text(), encoding="utf-8")
    with (source / "CMakeLists.txt").open("a", encoding="utf-8") as lists:
        lists.write(
            'list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")\n'
            "include(longpole OPTIONAL)\n"
        )


@pytest.mark.cmake
@pytest.mark.slow
def test_a_second_copy_of_the_module_in_a_subdirectory_registers_nothing_more(
    module_project: CMakeProject,
) -> None:
    """The include guard is per file, so the module guards on a global property instead."""
    sub = module_project.source_dir / "sub"
    sub.mkdir()
    (sub / "CMakeLists.txt").write_text("", encoding="utf-8")
    _write_copy(sub)
    with (module_project.source_dir / "CMakeLists.txt").open("a", encoding="utf-8") as lists:
        lists.write("add_subdirectory(sub)\n")

    said = _configure(module_project)
    assert said.count("longpole: recording into") == 1
    assert _callback(module_project)


@pytest.mark.cmake
@pytest.mark.slow
def test_a_dependency_that_includes_the_module_records_nothing_and_says_nothing(
    module_project: CMakeProject,
) -> None:
    """Only the top-level project records; a dependency's copy is silent, even with no longpole."""
    source = module_project.source_dir
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\nproject(consumer NONE)\nadd_subdirectory(dep)\n",
        encoding="utf-8",
    )
    dep = source / "dep"
    dep.mkdir()
    (dep / "CMakeLists.txt").write_text("project(dep NONE)\n", encoding="utf-8")
    _write_copy(dep)

    said = _disabled(module_project, executable=None)
    assert "longpole" not in said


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


# The module's CMAKE_VERSION < 4.3 branch cannot run here: the suite skips every session
# below 4.3. It was checked by hand with CMake 3.31.6 and 4.2.3: one warning, nothing registered.


@pytest.mark.cmake
@pytest.mark.slow
def test_module_records_a_ninja_multi_config_build(
    tmp_path: Path,
    cmake_binary: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two configurations still make one run; the core.cmake plugin warns it read the first."""
    if shutil.which("ninja") is None:
        pytest.skip("ninja not on PATH")
    project = make_project("module", tmp_path, cmake_binary, "Ninja Multi-Config")
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    (cmake_dir / "longpole.cmake").write_text(module_text(), encoding="utf-8")

    _configure(project, "-DCMAKE_CONFIGURATION_TYPES=Debug;Release")
    project.build("--config", "Debug")

    store = project.build_dir / ".longpole"
    assert main(["assemble", "--store", str(store)]) == 0
    capsys.readouterr()
    assert main(["enrich", "--store", str(store)]) == 0
    captured = capsys.readouterr()
    assert "2 configurations in the codemodel; read the first" in caplog.text
    assert (store / "runs" / captured.out.strip() / "enriched.json").is_file()


@pytest.mark.cmake
@pytest.mark.slow
def test_enable_and_disable_see_the_tree_the_module_records(
    module_project: CMakeProject, cmake_on_path: Path
) -> None:
    """A module-recorded tree is told apart from the query CMake really wrote."""
    _configure(module_project)
    build = str(module_project.build_dir)
    assert main(["enable", build, "--store", str(module_project.build_dir / "s")]) == 1
    assert main(["disable", build]) == 1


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
