"""The CMake module that records a build tree, and the protocol check `capture` makes for it."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from longpole import database
from longpole.cli import main
from longpole.cmake import fileapi
from longpole.commands.capture import MODULE_PROTOCOL
from longpole.store import Store
from tests.conftest import make_project
from tests.support.cmake import (
    EVERY_HOOK,
    LONGPOLE,
    MODULE,
    CMakeProject,
    data_minor,
    instrumentation_options,
)
from tests.support.database import rows
from tests.support.text import normalize
from tests.support.tools import missing_tool, require_tool

NO_QUERY = "no .cmake/instrumentation/v1/query/generated and no .cmake/api"


def test_module_text_holds_the_protocol_capture_speaks() -> None:
    """The module passes its own literal to capture; the two cannot drift apart."""
    assert f"set(protocol {MODULE_PROTOCOL})" in normalize(MODULE.read_text("utf-8"))


def test_capture_from_a_module_of_another_protocol_stores_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refusal comes before the index is read, and names the module file to copy."""
    store = tmp_path / "store"
    index = tmp_path / "missing-index.json"
    other = MODULE_PROTOCOL + 1

    code = main(["capture", str(store), str(index), "--module-protocol", str(other)])

    err = normalize(capsys.readouterr().err)
    assert code == 1
    assert f"module protocol {other} in the callback" in err
    assert f"copy {MODULE} into the project" in err
    assert not store.exists()


@pytest.mark.parametrize(
    "protocol",
    [[], ["--module-protocol", str(MODULE_PROTOCOL)]],
    ids=["default", "given"],
)
def test_capture_from_a_module_of_this_protocol_stores_the_build(
    tmp_path: Path, protocol: list[str]
) -> None:
    """The matching protocol, also the default one, passes on to the usual capture."""
    build = tmp_path / "build"
    data = build / ".cmake" / "instrumentation" / "v1" / "data"
    (data / "content").mkdir(parents=True)
    content = "content/cmake-2026-12-01T00-00-00-0000.json"
    (data / content).write_text("{}", encoding="utf-8")
    snippet = {"role": "cmakeBuild", "timeStart": 1, "duration": 1, "cmakeContent": content}
    (data / "snippet.json").write_text(json.dumps(snippet), encoding="utf-8")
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

    assert main(["capture", str(store), str(index), *protocol]) == 0
    assert [op.kind for op in Store(store).operations()] == ["build"]


@pytest.fixture
def module_project(tmp_path: Path, cmake_binary: Path) -> CMakeProject:
    """The ``module`` test project with the module copied into it the way a user does."""
    project = make_project("module", tmp_path, cmake_binary)
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    shutil.copy(MODULE, cmake_dir / "longpole.cmake")
    return project


def _configure(
    project: CMakeProject,
    *args: str,
    executable: Path | None = LONGPOLE,
    path_first: Path | None = None,
) -> str:
    """Configure and return everything CMake said, each run of whitespace as one space.

    CMake wraps a warning at a fixed width, so where a long temp path breaks a
    line depends on the length of that path, and a phrase can be split.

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
    return normalize(result.stdout + result.stderr)


def _callback(project: CMakeProject) -> str:
    """The one callback the module registered, as CMake wrote it into the generated query."""
    queries = sorted((project.instrumentation_dir / "query" / "generated").glob("*.json"))
    assert len(queries) == 1
    (callback,) = json.loads(queries[0].read_text("utf-8"))["callbacks"]
    return str(callback)


def _stub(directory: Path, body: str) -> Path:
    """A program named longpole that runs the shell commands ``body``."""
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
    # CMake writes the hooks and options back in its own order.
    assert sorted(query["hooks"]) == sorted(EVERY_HOOK)
    assert sorted(query["options"]) == sorted(instrumentation_options(cmake_version))
    assert query["version"] == {"major": 1, "minor": data_minor(cmake_version)}
    callback: str = query["callbacks"][0]
    # A command line: spaces split the arguments, so the callback is compared as written.
    assert callback.startswith(f"{LONGPOLE} capture --module-protocol {MODULE_PROTOCOL} ")
    assert '--label=sha:1 "--label=ci:a b"' in callback

    module_project.build()
    store = Store(module_project.build_dir / ".longpole")
    operations = store.operations()
    assert [store.manifest(op).hook for op in operations] == ["postGenerate", "postCMakeBuild"]
    assert {store.manifest(op).labels for op in operations} == {("sha:1", "ci:a b")}
    assert fileapi.read_reply(operations[0].path / "fileapi") is not None
    # The module asks for the toolchains too; the stored reply index names their file.
    (reply_index,) = (operations[0].path / "fileapi").glob("index-*.json")
    toolchains = json.loads(reply_index.read_text("utf-8"))["reply"]["toolchains-v1"]
    assert toolchains["jsonFile"].startswith("toolchains-v1-")
    assert (reply_index.parent / toolchains["jsonFile"]).is_file()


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
    ninja = require_tool("ninja")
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
    assert "longpole not found" in _without_longpole(module_project)


@pytest.mark.cmake
@pytest.mark.slow
def test_module_warns_about_a_longpole_that_is_gone(module_project: CMakeProject) -> None:
    """A cached path that no longer exists is dropped and searched for again, and not found."""
    said = _without_longpole(module_project, "-DLONGPOLE_EXECUTABLE=/nonexistent/longpole")
    assert "longpole not found" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_a_module_of_another_protocol_fails_at_each_hook(
    module_project: CMakeProject,
) -> None:
    """The module registers the callback, and capture refuses it at each hook and stores nothing.

    Configure and build still succeed: CMake prints what a failed callback said and goes on.
    """
    module = module_project.source_dir / "cmake" / "longpole.cmake"
    text = module.read_text("utf-8")
    module.write_text(
        text.replace(f"set(protocol {MODULE_PROTOCOL})", "set(protocol 999)"), encoding="utf-8"
    )

    said = _configure(module_project)
    assert "recording into" in said
    assert "module protocol 999 in the callback" in said
    built = module_project.build()
    assert "module protocol 999 in the callback" in normalize(built.stdout + built.stderr)
    assert not (module_project.build_dir / ".longpole").exists()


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
@pytest.mark.parametrize("bad", ['a"b', "a\\b", "a;b"], ids=["quote", "backslash", "semicolon"])
def test_module_refuses_a_store_it_cannot_pass_to_the_callback(
    module_project: CMakeProject, bad: str
) -> None:
    """The store goes into the callback like a label, and a semicolon would split it in two."""
    said = _disabled(module_project, f"-DLONGPOLE_STORE={bad}")
    assert f"/{bad} has a quote, a backslash, a semicolon or a whitespace" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_refuses_an_executable_with_a_semicolon(
    module_project: CMakeProject, tmp_path: Path
) -> None:
    """CMake would split the program path of the callback at the semicolon."""
    home = tmp_path / "a;b"
    home.mkdir()
    said = _disabled(module_project, executable=_stub(home, "exit 0"))
    # Not the path itself: CMake makes each list item of a -D path absolute, so the
    # refused value is the stub path cut at the semicolon with the cwd put in front of the rest.
    assert "has a quote, a backslash, a semicolon" in said


@pytest.mark.cmake
@pytest.mark.slow
def test_module_skips_empty_labels_and_keeps_a_label_that_starts_with_a_dash(
    module_project: CMakeProject,
) -> None:
    """`a;;b` is two labels, and `-x` is a value, not an option."""
    _configure(module_project, "-DLONGPOLE_LABELS=a;;-x;b")
    callback = _callback(module_project)
    # A command line: spaces split the arguments, so the callback is compared as written.
    assert callback.count("--label") == 3
    assert "--label=-x" in callback

    module_project.build()
    store = Store(module_project.build_dir / ".longpole")
    assert {store.manifest(op).labels for op in store.operations()} == {("a", "-x", "b")}


@pytest.mark.cmake
@pytest.mark.slow
@pytest.mark.parametrize("value", ["relative/store", ""], ids=["relative", "empty"])
def test_module_resolves_the_store_against_the_build_directory(
    module_project: CMakeProject, value: str
) -> None:
    """A relative path or an empty value lands under the build directory, never in the cwd."""
    _configure(module_project, f"-DLONGPOLE_STORE={value}")
    wanted = module_project.build_dir / (value or ".longpole")
    # A command line: the store is its last argument, since CMake appends the index after it.
    assert _callback(module_project).endswith(f" {wanted}")


@pytest.mark.cmake
@pytest.mark.slow
def test_module_finds_a_longpole_that_moved(module_project: CMakeProject, tmp_path: Path) -> None:
    """The cached path is dropped when the program is gone, and PATH is searched again."""
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    stub = _stub(old, "exit 0")
    assert "recording into" in _configure(module_project, executable=stub)

    stub.rename(new / "longpole")
    said = _configure(module_project, executable=None, path_first=new)
    assert "recording into" in said
    # A command line: the program path comes first, compared as written.
    assert _callback(module_project).startswith(str(new / "longpole"))


@pytest.mark.cmake
@pytest.mark.slow
def test_module_records_with_spaces_and_a_colon_in_the_executable_and_the_store(
    module_project: CMakeProject, tmp_path: Path
) -> None:
    """Spaces are quoted by CMake and a colon stays, and the capture lands where it was told."""
    home = tmp_path / "a b"
    home.mkdir()
    wrapper = _stub(home, f'exec "{LONGPOLE}" "$@"')
    # The colon too: file(TO_CMAKE_PATH) would read it as a list separator.
    store = tmp_path / "s t:u" / "store"

    _configure(module_project, f"-DLONGPOLE_STORE={store}", executable=wrapper)
    module_project.build()
    assert [op.kind for op in Store(store).operations()] == ["configure", "build"]


def _write_copy(source: Path) -> None:
    """Copy the module into ``source``/cmake and include it, as a project does."""
    (source / "cmake").mkdir(exist_ok=True)
    shutil.copy(MODULE, source / "cmake" / "longpole.cmake")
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
    """A copy in a subdirectory of the top-level project returns at once."""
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
@pytest.mark.parametrize("dep_lists", ["", "project(dep NONE)\n"], ids=["bare", "project"])
def test_a_dependency_that_includes_the_module_declares_and_records_nothing(
    module_project: CMakeProject,
    dep_lists: str,
) -> None:
    """Only the top-level directory records; a dependency's copy leaves no trace."""
    source = module_project.source_dir
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\nproject(consumer NONE)\nadd_subdirectory(dep)\n",
        encoding="utf-8",
    )
    dep = source / "dep"
    dep.mkdir()
    (dep / "CMakeLists.txt").write_text(dep_lists, encoding="utf-8")
    _write_copy(dep)

    said = _disabled(module_project, executable=None)
    assert "longpole" not in said
    cache = (module_project.build_dir / "CMakeCache.txt").read_text(encoding="utf-8")
    assert "LONGPOLE" not in cache


# The module's CMAKE_VERSION < 4.3 branch cannot run here: the suite skips every session
# below 4.3. It was checked by hand with CMake 3.31.6 and 4.2.3: one warning, nothing registered.


@pytest.mark.cmake
@pytest.mark.slow
def test_module_records_a_ninja_multi_config_build(
    tmp_path: Path,
    cmake_binary: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two configurations still make one report, which warns that the first was read."""
    require_tool("ninja")
    project = make_project("module", tmp_path, cmake_binary, "Ninja Multi-Config")
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    shutil.copy(MODULE, cmake_dir / "longpole.cmake")

    _configure(project, "-DCMAKE_CONFIGURATION_TYPES=Debug;Release")
    project.build("--config", "Debug")

    store = project.build_dir / ".longpole"
    report = tmp_path / "report.db"
    assert main(["report", str(store), "--output", str(report)]) == 0
    with closing(database.open_read_only(report)) as conn:
        warnings = [str(text) for (text,) in rows(conn, "SELECT text FROM warnings")]
    read_first = "2 configurations in the codemodel; read the first"
    assert any(read_first in normalize(w) for w in warnings)
    assert "2 configurations in the codemodel" in normalize(caplog.text)


@pytest.mark.cmake
@pytest.mark.slow
def test_module_says_so_when_the_generator_records_no_steps(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Xcode builds do not go through the launcher, so the module warns and registers nothing."""
    if sys.platform != "darwin":
        pytest.skip("Xcode runs only on macOS")
    # The Command Line Tools ship an xcodebuild that only says Xcode is missing.
    if subprocess.run([require_tool("xcodebuild"), "-version"], capture_output=True).returncode:
        missing_tool("Xcode is not installed")
    project = make_project("module", tmp_path, cmake_binary, "Xcode")
    cmake_dir = project.source_dir / "cmake"
    cmake_dir.mkdir()
    shutil.copy(MODULE, cmake_dir / "longpole.cmake")
    assert "records no build steps" in _disabled(project)
