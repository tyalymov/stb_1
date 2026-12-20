"""Hand-made runs for tests of the stages after assemble, and a way to analyze one in memory."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from longpole.analyze import analyze_run
from longpole.enriched import Graph
from longpole.graph import ExecutionGraph
from longpole.model import BuildHeader, PluginStatus, Tree
from longpole.paths import RootedPath
from longpole.plugins.api import Plugin
from longpole.report import Report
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
) -> Run:
    """A run of the commands and targets, with an ok ``core.cmake`` unless ``plugins`` says else."""
    statuses = (
        (PluginStatus(id="core.cmake", version="0", status="ok", elapsed_ms=1),)
        if plugins is None
        else tuple(plugins)
    )
    return Run(
        run=RunHeader(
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


def header_of(header: RunHeader) -> BuildHeader:
    """The report header of a hand-made run: its roots, labels and build tree."""
    return BuildHeader(
        build="2026-12-17_10-15-00.123",
        key="2026-12-17_10-14-00.0000_a1b2c3",
        tree=None
        if header.build_dir is None
        else Tree(build_dir=header.build_dir, cmake_version="4.4.4", generator="Ninja"),
        source_dir=header.source_dir,
        source_root=header.source_root,
        labels=header.labels,
        tool_version=header.tool_version,
    )


@dataclass(frozen=True, kw_only=True)
class Analysed:
    """What an in-memory analyze left.

    Attributes:
        graph: The graph the enrich plugins built: nodes by id, edges by key.
        report: The report, with one status per plugin.
    """

    graph: Graph
    report: Report


def analysed(
    run: Run, *plugins: Plugin, top: int = 10, store_root: Path = Path("/nowhere")
) -> Analysed:
    """Run the plugins, in the order given, over the run in memory, as ``analyze`` does."""
    graph = ExecutionGraph(run)
    report = analyze_run(graph, plugins, top=top, header=header_of(run.run), store_root=store_root)
    return Analysed(graph=graph.freeze(), report=report)
