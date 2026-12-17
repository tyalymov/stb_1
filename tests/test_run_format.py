"""``run.json`` round-trips through its model and obeys its published schema."""

# jsonschema ships partial type information; only the validator calls are affected.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from dataclasses import asdict, replace
from importlib import resources
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator

from longpole.errors import RunFormatError
from longpole.model import DataVersion, Environment, HostLoad, PluginStatus, ProcessMetrics
from longpole.paths import RootedPath
from longpole.run import (
    RUN_FILE,
    RUN_FORMAT_VERSION,
    Attachment,
    Command,
    Frame,
    Host,
    Output,
    Run,
    RunHeader,
    Session,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
    TestDefinition,
    read_run,
    write_run,
)

SOURCE = RootedPath(root="source", path="sub/CMakeLists.txt")
BUILD = RootedPath(root="build", path=".")
TRACE = Frame(file=SOURCE, line=39, command="add_library")


def full_run() -> Run:
    """A run that uses every field, optional ones included."""
    return Run(
        run=RunHeader(
            id="20261217T101500.123Z-a1b2c3",
            labels=("sha:abc",),
            tool_version="0.1.0",
            build_dir="/w/proj/build",
            source_dir="/w/proj/sub",
            source_root="/w/proj",
        ),
        sessions=(
            Session(
                kind="configure",
                capture="20261217T100000.001Z-0a0b0c",
                hook="postGenerate",
                data_version=DataVersion(major=1, minor=2),
                start_ms=1765965600001,
                duration_ms=812,
                environment=Environment(
                    cmake_version="4.5.1", generator="Ninja", cpu_count=10, ccache={"hits": "3"}
                ),
                host=Host(
                    os_name="macOS",
                    os_version="15.1",
                    hostname="h",
                    processor_name="M3",
                    logical_cpus=10,
                    physical_cpus=10,
                    total_memory_mib=32768,
                    extra={"vendor": "apple"},
                ),
            ),
        ),
        targets=TargetGraph(
            nodes=(
                Target(
                    id="b::@6890",
                    name="b",
                    type="SHARED_LIBRARY",
                    labels=("core",),
                    defined_at=(TRACE,),
                    artifacts=(RootedPath(root="build", path="libb.dylib"),),
                    sources=(
                        Source(
                            path=RootedPath(root="build", path="gen_b.c"),
                            generated=True,
                            language="C",
                        ),
                    ),
                ),
            ),
            edges=(
                TargetEdge(
                    kind="links",
                    target="b::@6890",
                    dependency="a::@6890",
                    fragment=None,
                    backtrace=(TRACE,),
                ),
                TargetEdge(
                    kind="links", target="c::@6890", dependency=None, fragment="-lm", backtrace=()
                ),
            ),
        ),
        commands=(
            Command(
                id="build:3",
                session="build",
                role="compile",
                argv=("/usr/bin/cc", "-c", "gen_b.c"),
                working_dir=BUILD,
                result=0,
                start_ms=1765965601000,
                duration_ms=24,
                outputs=(Output(path=RootedPath(root="build", path="b.o"), size=552),),
                target="b",
                source=RootedPath(root="build", path="gen_b.c"),
                language="C",
                config=None,
                test_name=None,
                metrics=ProcessMetrics(max_rss_kib=27216, user_time_us=10889, system_time_us=9964),
                host_load=HostLoad(
                    memory_used_before_kib=1.0,
                    memory_used_after_kib=2.0,
                    load_average_before=0.5,
                    load_average_after=0.75,
                ),
                extra={"traceFile": "compile-trace/gen_b.c-1f.json"},
            ),
            Command(
                id="build:4",
                session="build",
                role="build",
                argv=None,
                working_dir=RootedPath(root="external", path="/tmp"),
                result=None,
                start_ms=1,
                duration_ms=2,
                outputs=(),
                target=None,
                source=None,
                language=None,
                config=None,
                test_name=None,
                metrics=None,
                host_load=None,
                extra={},
            ),
        ),
        tests=(
            TestDefinition(
                name="hello_runs",
                config=None,
                argv=("/w/proj/build/hello",),
                program=RootedPath(root="build", path="hello"),
                working_dir=BUILD,
                defined_at=(Frame(file=SOURCE, line=None, command=None),),
                properties={"WORKING_DIRECTORY": "/w/proj/build"},
            ),
        ),
        attachments=(
            Attachment(
                id="core.cmake/0",
                kind="clang-time-trace",
                plugin="core.cmake",
                path="captures/x/raw/core.cmake/data/compile-trace/a.json",
                command="build:3",
            ),
        ),
        ext={"acme.sccache": {"hits": 12}},
        plugins=(
            PluginStatus(id="core.cmake", version="0.1.0", status="ok", elapsed_ms=41),
            PluginStatus(
                id="acme.x",
                version="1",
                status="failed",
                elapsed_ms=1,
                message="boom",
                warnings=("w",),
            ),
        ),
        warnings=("3 build captures; took the newest",),
    )


def empty_run() -> Run:
    """What assemble writes for an empty store."""
    return Run(
        run=RunHeader(
            id="20261217T101500.123Z-a1b2c3",
            labels=(),
            tool_version="0.1.0",
            build_dir=None,
            source_dir=None,
            source_root=None,
        ),
        sessions=(),
        targets=TargetGraph(),
        commands=(),
        tests=(),
        attachments=(),
        ext={},
        plugins=(),
        warnings=("no captures",),
    )


def schema_errors(document: object) -> list[str]:
    """Violations of ``run.schema.json``, as messages."""
    text = resources.files("longpole.schemas").joinpath("run.schema.json").read_text("utf-8")
    validator = Draft202012Validator(json.loads(text))
    return [error.message for error in validator.iter_errors(cast(Any, document))]


def document_of(run: Run) -> Any:
    """The run as parsed JSON, the way a reader sees the file."""
    return json.loads(json.dumps(asdict(run)))


@pytest.mark.parametrize("make", [full_run, empty_run])
def test_a_run_reads_back_as_it_was_written(tmp_path: Path, make: Any) -> None:
    """Every field survives the file, absent ones included."""
    run = cast(Run, make())
    write_run(tmp_path, run)
    assert read_run(tmp_path) == run


@pytest.mark.parametrize("make", [full_run, empty_run])
def test_what_is_written_matches_the_schema(tmp_path: Path, make: Any) -> None:
    """The schema and the serialisation cannot drift apart."""
    write_run(tmp_path, cast(Run, make()))
    document = json.loads((tmp_path / RUN_FILE).read_text("utf-8"))
    assert schema_errors(document) == []


def test_the_schema_rejects_unknown_keys_and_another_format_version() -> None:
    """Closed objects catch a misspelt field; the version is pinned to 1."""
    document = document_of(full_run())
    assert schema_errors({**document, "surprise": 1})
    assert schema_errors({**document, "format_version": 2})
    document["commands"][0]["role_name"] = "x"
    assert schema_errors(document)


def test_the_schema_leaves_plugin_data_open() -> None:
    """``ext``, ``extra`` and ``properties`` hold whatever their owners put there."""
    document = document_of(full_run())
    document["ext"]["acme.other"] = {"anything": [1, "two"]}
    document["commands"][0]["extra"]["anything"] = None
    document["tests"][0]["properties"]["ENVIRONMENT"] = ["A=1"]
    assert schema_errors(document) == []


def test_another_format_version_is_refused(tmp_path: Path) -> None:
    """A reader does not guess at a layout it does not know."""
    write_run(tmp_path, replace(empty_run(), format_version=RUN_FORMAT_VERSION + 1))
    with pytest.raises(RunFormatError, match="format version 2"):
        read_run(tmp_path)


def test_a_malformed_run_is_named_in_the_error(tmp_path: Path) -> None:
    """A wrong field type surfaces as a run format error that names the file."""
    document = document_of(empty_run())
    document["run"]["id"] = 7
    (tmp_path / RUN_FILE).write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(RunFormatError, match=r"run\.json.*'id'"):
        read_run(tmp_path)
    (tmp_path / RUN_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(RunFormatError, match="not JSON"):
        read_run(tmp_path)


def test_a_directory_without_a_run_is_not_found(tmp_path: Path) -> None:
    """Missing is not malformed."""
    with pytest.raises(FileNotFoundError):
        read_run(tmp_path)
