"""Snippets become run commands, with every data version and edge case covered."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cmake.snippets import (
    command_from_snippet,
    read_show_only,
)
from longpole.errors import SnippetFormatError
from longpole.jsonfields import Json
from longpole.model import HostLoad, ProcessMetrics
from longpole.paths import PathRoots, RootedPath
from longpole.run import Command, Output
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import InstrumentationQuery, instrumentation_options


def _compile_snippet(minor: int = 0, **overrides: object) -> Json:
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
    with pytest.raises(SnippetFormatError, match=r"gone\.json"):
        read_show_only(tmp_path / "gone.json")
    bad = tmp_path / "ctest-1.json"
    bad.write_text(json.dumps(_compile_snippet(showOnly="yes")), encoding="utf-8")
    with pytest.raises(SnippetFormatError, match="field 'showOnly' must be a boolean"):
        read_show_only(bad)


ROOTS = PathRoots.of(source=["/src"], build=["/build"])


def _command(snippet: Json) -> Command:
    return command_from_snippet(snippet, id="build:3", session="build", roots=ROOTS)


def test_a_snippet_becomes_a_command_with_rooted_paths_and_sized_outputs() -> None:
    """Outputs are relative to the working dir; the source is absolute and rooted."""
    command = _command(
        _compile_snippet(
            source="/src/lib/a.c", outputs=["CMakeFiles/a.o"], outputSizes=[7], testName="fast"
        )
    )
    assert command.id == "build:3"
    assert command.session == "build"
    assert command.role == "compile"
    assert command.command_line == "cc -c /src/a.c -o a.o"
    assert command.working_dir == RootedPath(root="build", path=".")
    assert command.source == RootedPath(root="source", path="lib/a.c")
    assert command.outputs == (
        Output(path=RootedPath(root="build", path="CMakeFiles/a.o"), size=7),
    )
    assert (command.result, command.start_ms, command.duration_ms) == (0, 1700000000000, 12)
    assert (command.target, command.language, command.test_name) == ("a", "C", "fast")


def test_an_empty_config_is_none() -> None:
    """Single-config generators write an empty string."""
    assert _command(_compile_snippet(config="")).config is None
    assert _command(_compile_snippet(config="Debug")).config == "Debug"


def test_unmapped_fields_are_kept_and_the_version_is_dropped() -> None:
    snippet = _compile_snippet(
        minor=1,
        traceFile="compile-trace/a.json",
        futureField={"nested": [1]},
    )
    command = _command(snippet)
    assert command.extra == {
        "traceFile": "compile-trace/a.json",
        "futureField": {"nested": [1]},
        "targetLabels": ["core"],
        "cmakeContent": "content/cmake-1.json",
    }


def test_metrics_and_host_load_are_mapped() -> None:
    command = _command(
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
    plain = _command(_compile_snippet())
    assert plain.metrics is None
    assert plain.host_load is None


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"outputSizes": []}, id="sizes-differ"),
        pytest.param({"workingDir": "build"}, id="relative-working-dir"),
        pytest.param({"duration": "fast"}, id="wrong-type"),
        pytest.param({"stdout": 1}, id="output-not-a-string"),
    ],
)
def test_a_snippet_that_does_not_fit_is_a_format_error(overrides: Json) -> None:
    snippet = _compile_snippet()
    snippet.update(overrides)
    with pytest.raises(SnippetFormatError, match="build:3"):
        _command(snippet)


def test_null_metrics_and_result_are_none() -> None:
    """CMake writes ``null`` where it could not measure."""
    command = _command(_compile_snippet(minor=2, processMetrics=None, result=None))
    assert command.metrics is None
    assert command.result is None


def test_a_null_load_average_is_none() -> None:
    """CMake writes ``null`` when the load average is not above zero, as on an idle host."""
    command = _command(
        _compile_snippet(
            minor=2,
            dynamicSystemInformation={
                "beforeHostMemoryUsed": 1.0,
                "afterHostMemoryUsed": 2.0,
                "beforeCPULoadAverage": None,
                "afterCPULoadAverage": 0.25,
            },
        )
    )
    assert command.host_load == HostLoad(
        memory_used_before_kib=1.0,
        memory_used_after_kib=2.0,
        load_average_before=None,
        load_average_after=0.25,
    )


def test_the_command_line_is_kept_as_cmake_wrote_it() -> None:
    """CMake does not shell-quote the line, so its quotes and backslashes stay."""
    line = r"""/usr/bin/cc -DBS=a\b "-DNAME="a b"" -DS='x' -c "/tmp/x/src dir/u v.c" """.strip()
    assert _command(_compile_snippet(command=line)).command_line == line


def test_a_build_snippet_has_no_command_line() -> None:
    """CMake leaves ``command`` out of a ``build`` snippet."""
    snippet = _compile_snippet(role="build")
    del snippet["command"]
    assert _command(snippet).command_line is None


@pytest.mark.cmake
def test_real_build_snippets_become_commands(tmp_path: Path, cmake_binary: Path) -> None:
    version = cmake_version_of(cmake_binary)
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=("postCMakeBuild",),
            callbacks=(project.callback,),
            options=instrumentation_options(version),
        )
    )
    project.configure()
    project.build()
    (capture,) = project.captured()
    roots = PathRoots.of(source=[str(project.source_dir)], build=[str(project.build_dir)])
    commands: list[Command] = []
    for number, document in enumerate(capture.snippets):
        command = command_from_snippet(document, id=f"build:{number}", session="build", roots=roots)
        assert "version" not in command.extra
        commands.append(command)
    compiles = [c for c in commands if c.role == "compile"]
    assert {c.target for c in compiles} == {"a", "b", "c"}
    assert all(c.host_load is not None for c in compiles)
    has_metrics = all(c.metrics is not None for c in compiles)
    assert has_metrics == (version[:2] >= (4, 5)), "metrics come with data 1.2"
    for command in compiles:
        assert command.config is None
        assert command.source is not None
        assert command.source.root == "build"
        assert command.outputs[0].path.root == "build"
        assert command.outputs[0].size > 0
