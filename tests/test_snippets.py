"""Indexes and snippets become run commands, with every data version and edge case covered."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cmake.snippets import (
    MAPPED_FIELDS,
    command_from_snippet,
    read_index,
    read_show_only,
)
from longpole.errors import IndexFormatError, SnippetFormatError
from longpole.jsonfields import Json
from longpole.model import DataVersion, HostLoad, ProcessMetrics
from longpole.paths import PathRoots, RootedPath
from longpole.run import Command, Output
from tests.conftest import BuiltChain


def _compile_snippet(minor: int = 0, **overrides: object) -> Json:
    """A compile snippet of the given data minor version."""
    snippet: Json = {
        "version": {"major": 1, "minor": minor},
        "role": "compile",
        "command": "cc -c /src/a.c -o a.o",
        "workingDir": "/build",
        "result": 0,
        "timeStart": 1700000000000,
        "duration": 12,
        "target": "a",
        "targetLabels": ["core"],
        "language": "C",
        "source": "/src/a.c",
        "outputs": ["a.o"],
        "outputSizes": [100],
        "config": "",
        "cmakeContent": "content/cmake-1.json",
    }
    snippet.update(overrides)
    return snippet


def _write_index(directory: Path, snippets: list[str], **overrides: object) -> Path:
    """Write a minimal index file into ``directory``."""
    index: Json = {
        "version": {"major": 1, "minor": 0},
        "buildDir": str(directory / "build"),
        "dataDir": str(directory),
        "hook": "postCMakeBuild",
        "snippets": snippets,
    }
    index.update(overrides)
    path = directory / "index.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    return path


def test_empty_index_lists_no_snippets(tmp_path: Path) -> None:
    """``postCMakeWorkflow`` hands over an index with no snippets; that reads as zero."""
    index = read_index(_write_index(tmp_path, [], hook="postCMakeWorkflow"))
    assert index.hook == "postCMakeWorkflow"
    assert index.snippet_paths == ()


def test_index_resolves_snippets_against_data_dir(tmp_path: Path) -> None:
    """Snippet paths are joined to the recorded dataDir, or to an override for relocated copies."""
    (tmp_path / "compile-1.json").write_text(json.dumps(_compile_snippet()), encoding="utf-8")
    path = _write_index(tmp_path, ["compile-1.json"])

    index = read_index(path)
    assert index.snippet_paths == (tmp_path / "compile-1.json",)
    assert index.version == DataVersion(major=1, minor=0)
    assert index.build_dir == tmp_path / "build"
    assert index.system is None
    assert index.trace_path is None

    elsewhere = tmp_path / "copy"
    elsewhere.mkdir()
    relocated = read_index(path, data_dir=elsewhere)
    assert relocated.snippet_paths == (elsewhere / "compile-1.json",)


def test_show_only_is_read_from_the_snippet(tmp_path: Path) -> None:
    """Only ``ctest -N`` writes ``showOnly``; a snippet without it is a real run."""
    listing = tmp_path / "ctest-1.json"
    listing.write_text(json.dumps(_compile_snippet(role="ctest", showOnly=True)), encoding="utf-8")
    ran = tmp_path / "ctest-2.json"
    ran.write_text(json.dumps(_compile_snippet(role="ctest", showOnly=False)), encoding="utf-8")
    plain = tmp_path / "compile-1.json"
    plain.write_text(json.dumps(_compile_snippet()), encoding="utf-8")
    assert [read_show_only(path) for path in (listing, ran, plain)] == [True, False, False]


def test_a_missing_or_mistyped_snippet_is_an_error_when_asking_show_only(tmp_path: Path) -> None:
    """A listed snippet that is gone is a real failure; a mistyped flag is a format error."""
    with pytest.raises(FileNotFoundError):
        read_show_only(tmp_path / "gone.json")
    bad = tmp_path / "ctest-1.json"
    bad.write_text(json.dumps(_compile_snippet(showOnly="yes")), encoding="utf-8")
    with pytest.raises(SnippetFormatError, match="showOnly"):
        read_show_only(bad)


def test_non_json_index_is_a_format_error(tmp_path: Path) -> None:
    """Garbage in the index file is named as such."""
    path = tmp_path / "index.json"
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(IndexFormatError, match="not JSON"):
        read_index(path)


@pytest.mark.cmake
@pytest.mark.slow
def test_real_indexes_read_back_with_every_snippet(built_chain: BuiltChain) -> None:
    """What CMake wrote for the chain fixture reads back with roles that match the raw counts."""
    expected_minor = {3: 0, 4: 1, 5: 2}[built_chain.version[1]]
    for capture in built_chain.captures:
        index = read_index(
            capture.directory / "index.json", data_dir=capture.directory / "snippets"
        )

        assert index.version == DataVersion(major=1, minor=expected_minor)
        assert index.hook == capture.hook
        assert index.build_dir == built_chain.project.build_dir
        roles: dict[str, int] = {}
        for path in index.snippet_paths:
            role = json.loads(path.read_text(encoding="utf-8"))["role"]
            roles[role] = roles.get(role, 0) + 1
        assert roles == capture.roles()

        assert index.system is not None
        assert index.system.logical_cpus is not None
        assert index.system.logical_cpus > 0


ROOTS = PathRoots.of(build_dir="/build", source_root="/src")


def _command(snippet: Json) -> tuple[Command, tuple[str, ...]]:
    return command_from_snippet(snippet, id="build:3", session="build", roots=ROOTS)


def test_a_snippet_becomes_a_command_with_rooted_paths_and_sized_outputs() -> None:
    """Outputs are relative to the working dir; the source is absolute and rooted."""
    command, warnings = _command(
        _compile_snippet(source="/src/lib/a.c", outputs=["CMakeFiles/a.o"], outputSizes=[7])
    )
    assert warnings == ()
    assert command.id == "build:3"
    assert command.session == "build"
    assert command.role == "compile"
    assert command.command_line == "cc -c /src/a.c -o a.o"
    assert command.argv == ("cc", "-c", "/src/a.c", "-o", "a.o")
    assert command.working_dir == RootedPath(root="build", path=".")
    assert command.source == RootedPath(root="source", path="lib/a.c")
    assert command.outputs == (
        Output(path=RootedPath(root="build", path="CMakeFiles/a.o"), size=7),
    )
    assert (command.result, command.start_ms, command.duration_ms) == (0, 1700000000000, 12)
    assert (command.target, command.language) == ("a", "C")


def test_an_empty_config_is_none() -> None:
    """Single-config generators write an empty string; the run says no configuration."""
    assert _command(_compile_snippet(config=""))[0].config is None
    assert _command(_compile_snippet(config="Debug"))[0].config == "Debug"


def test_the_command_line_is_split_and_a_broken_one_stays_whole_with_a_warning() -> None:
    """An unbalanced quote cannot be split; the line is kept as one word."""
    command, _ = _command(_compile_snippet(command="cc -DNAME='a b' x.c"))
    assert command.argv == ("cc", "-DNAME=a b", "x.c")
    broken, warnings = _command(_compile_snippet(command="cc -DNAME='a b"))
    assert broken.argv == ("cc -DNAME='a b",)
    assert len(warnings) == 1
    assert warnings[0].startswith("build:3")


def test_a_build_snippet_has_no_argv() -> None:
    """CMake records no command line for the plain ``build`` role."""
    snippet = _compile_snippet(role="build")
    del snippet["command"]
    assert _command(snippet)[0].argv is None


def test_unmapped_fields_are_kept_and_the_version_is_dropped() -> None:
    """Only ``version`` is dropped: stdout, trace file, labels and unknown fields go to extra."""
    snippet = _compile_snippet(
        minor=1, stdout="out", stderr="", traceFile="compile-trace/a.json", futureField=[1]
    )
    command, _ = _command(snippet)
    assert command.extra == {
        "stdout": "out",
        "stderr": "",
        "traceFile": "compile-trace/a.json",
        "futureField": [1],
        "targetLabels": ["core"],
        "cmakeContent": "content/cmake-1.json",
    }
    assert MAPPED_FIELDS | set(command.extra) | {"version"} >= set(snippet)


def test_metrics_and_host_load_are_mapped() -> None:
    """Data 1.1 and 1.2 extras land in their own fields, and are None otherwise."""
    command, _ = _command(
        _compile_snippet(
            minor=2,
            processMetrics={"maxRSS": 5, "userTime": 6, "systemTime": 7},
            dynamicSystemInformation={
                "beforeHostMemoryUsed": 1.0,
                "afterHostMemoryUsed": 2.0,
                "beforeCPULoadAverage": 0.5,
                "afterCPULoadAverage": 0.25,
            },
        )
    )
    assert command.metrics == ProcessMetrics(max_rss_kib=5, user_time_us=6, system_time_us=7)
    assert command.host_load == HostLoad(
        memory_used_before_kib=1.0,
        memory_used_after_kib=2.0,
        load_average_before=0.5,
        load_average_after=0.25,
    )
    plain, _ = _command(_compile_snippet())
    assert plain.metrics is None
    assert plain.host_load is None


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"outputSizes": []}, id="sizes-differ"),
        pytest.param({"workingDir": "build"}, id="relative-working-dir"),
        pytest.param({"duration": "fast"}, id="wrong-type"),
    ],
)
def test_a_snippet_that_does_not_fit_is_a_format_error(overrides: Json) -> None:
    """The error names the command id."""
    snippet = _compile_snippet()
    snippet.update(overrides)
    with pytest.raises(SnippetFormatError, match="build:3"):
        _command(snippet)


def test_null_metrics_and_result_are_none() -> None:
    """CMake writes ``null`` where it could not measure; that is not an error."""
    command, _ = _command(_compile_snippet(minor=2, processMetrics=None, result=None))
    assert command.metrics is None
    assert command.result is None


def test_the_command_line_is_kept_as_cmake_wrote_it() -> None:
    """CMake does not shell-quote the line, so the raw text is the fact and argv a guess."""
    line = r"""/usr/bin/cc -DBS=a\b "-DNAME="a b"" -DS='x' -c "/tmp/x/src dir/u v.c" """.strip()
    command, _ = _command(_compile_snippet(command=line))
    assert command.command_line == line
    assert command.argv is not None
    assert command.argv[0] == "/usr/bin/cc"


def test_a_build_snippet_has_no_command_line() -> None:
    """The ``build`` role is recorded without a command."""
    command, _ = _command({**_compile_snippet(), "role": "build", "command": None})
    assert command.command_line is None
    assert command.argv is None


@pytest.mark.cmake
@pytest.mark.slow
def test_real_build_snippets_become_commands_without_losing_a_field(
    built_chain: BuiltChain,
) -> None:
    """On a real build every snippet maps, and what the model has no slot for is in extra."""
    capture = built_chain.build_capture
    index = read_index(capture.directory / "index.json", data_dir=capture.directory / "snippets")
    project = built_chain.project
    roots = PathRoots.of(build_dir=str(project.build_dir), source_root=str(project.source_dir))
    commands: list[Command] = []
    for number, path in enumerate(index.snippet_paths):
        document = json.loads(path.read_text(encoding="utf-8"))
        command, warnings = command_from_snippet(
            document, id=f"build:{number}", session="build", roots=roots
        )
        assert warnings == ()
        assert "version" not in command.extra
        assert set(document) <= MAPPED_FIELDS | set(command.extra) | {"version"}
        commands.append(command)
    compiles = [c for c in commands if c.role == "compile"]
    assert {c.target for c in compiles} == {"a", "b", "c"}
    assert all(c.host_load is not None for c in compiles)
    has_metrics = all(c.metrics is not None for c in compiles)
    assert has_metrics == (built_chain.version[:2] >= (4, 5)), "metrics come with data 1.2"
    for command in compiles:
        assert command.config is None
        assert command.source is not None
        assert command.source.root == "build"
        assert command.outputs[0].path.root == "build"
        assert command.outputs[0].size > 0
        assert command.argv is not None
        assert command.argv[0].endswith("cc")
