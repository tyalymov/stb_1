"""Hand-made runs for tests of the stages after assemble."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from longpole.enriched import ENRICHED_FILE
from longpole.model import PluginStatus
from longpole.paths import RootedPath
from longpole.run import (
    Command,
    EdgeKind,
    Frame,
    Output,
    Run,
    RunHeader,
    SessionKind,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
    TestDefinition,
)
from tests.support.schemas import enriched_errors

BUILD = RootedPath(root="build", path=".")


@dataclass
class CMakeStandIn:
    """Stands in for ``core.cmake``, which the enrich plugins require; it has no enrich hook."""

    id: str = "core.cmake"
    requires: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1


def build_file(path: str) -> RootedPath:
    """A path under the build tree."""
    return RootedPath(root="build", path=path)


def source_file(path: str) -> RootedPath:
    """A path under the source tree."""
    return RootedPath(root="source", path=path)


def command(
    id_: str,
    role: str,
    *,
    start: int = 0,
    duration: int = 10,
    session: SessionKind = "build",
    target: str | None = None,
    source: str | None = None,
    outputs: Sequence[str] = (),
    test_name: str | None = None,
    result: int | None = 0,
    language: str | None = None,
    config: str | None = None,
) -> Command:
    """One command; ``outputs`` are build paths of 100 bytes each, ``source`` a source path."""
    return Command(
        id=id_,
        session=session,
        role=role,
        command_line=None if role == "build" else f"cmd {id_}",
        argv=None,
        working_dir=BUILD,
        result=result,
        start_ms=start,
        duration_ms=duration,
        outputs=tuple(Output(path=build_file(path), size=100) for path in outputs),
        target=target,
        source=None if source is None else source_file(source),
        language=language,
        config=config,
        test_name=test_name,
        metrics=None,
        host_load=None,
        extra={},
    )


def target(
    fileapi_id: str,
    name: str,
    *,
    type_: str = "STATIC_LIBRARY",
    imported: bool = False,
    artifacts: Sequence[str] = (),
    generated: Sequence[str] = (),
) -> Target:
    """A target; ``generated`` are build-relative sources the build produces."""
    return Target(
        id=fileapi_id,
        name=name,
        type=type_,
        imported=imported,
        labels=(),
        defined_at=(),
        artifacts=tuple(build_file(path) for path in artifacts),
        sources=tuple(
            Source(path=build_file(path), generated=True, language="C") for path in generated
        ),
    )


def links(dependent: str, dependency: str) -> TargetEdge:
    """A ``links`` edge between two File API ids."""
    return TargetEdge(
        kind="links", target=dependent, dependency=dependency, fragment=None, backtrace=()
    )


def target_edge(
    kind: EdgeKind,
    dependent: str,
    dependency: str,
    *,
    line: int | None = None,
    command: str | None = None,
) -> TargetEdge:
    """A target edge of any kind; ``line`` gives it a backtrace frame in ``CMakeLists.txt``."""
    frames = (
        ()
        if line is None
        else (Frame(file=source_file("CMakeLists.txt"), line=line, command=command),)
    )
    return TargetEdge(
        kind=kind, target=dependent, dependency=dependency, fragment=None, backtrace=frames
    )


def listed_test(
    name: str, program: str | None = None, *, line: int | None = None
) -> TestDefinition:
    """A test of the listing; ``program`` is a build-relative path, ``line`` its ``add_test``."""
    return TestDefinition(
        name=name,
        config=None,
        argv=None,
        program=None if program is None else build_file(program),
        working_dir=None,
        defined_at=()
        if line is None
        else (Frame(file=source_file("CMakeLists.txt"), line=line, command="add_test"),),
        properties={},
    )


def run_of(
    *commands: Command,
    targets: Sequence[Target] = (),
    edges: Sequence[TargetEdge] = (),
    tests: Sequence[TestDefinition] = (),
    plugins: Sequence[PluginStatus] | None = None,
    run_id: str = "20261217T101500.123Z-a1b2c3",
) -> Run:
    """A run of the commands and targets, with an ok ``core.cmake`` unless ``plugins`` says else."""
    statuses = (
        (PluginStatus(id="core.cmake", version="0", status="ok", elapsed_ms=1),)
        if plugins is None
        else tuple(plugins)
    )
    return Run(
        run=RunHeader(
            id=run_id,
            labels=(),
            tool_version="0",
            build_dir="/b",
            source_dir="/s",
            source_root="/s",
        ),
        sessions=(),
        targets=TargetGraph(nodes=tuple(targets), edges=tuple(edges)),
        commands=commands,
        tests=tuple(tests),
        attachments=(),
        ext={},
        plugins=statuses,
        warnings=(),
    )


def validate_enriched(directory: Path) -> None:
    """Assert that ``enriched.json`` in a run directory obeys the published schema."""
    document = json.loads((directory / ENRICHED_FILE).read_text("utf-8"))
    assert enriched_errors(document) == []
