"""Hand-made runs for tests of the plugins, and a way to analyze one in memory.

:func:`analysed` always runs the core around the plugins a test chooses, as
``analyze`` will. Tests read what the core reports through
:func:`core_warnings` and :func:`core_failures`, and the statuses of their own
plugins through :func:`plugin_statuses`, so they do not depend on the core
being a set of plugins.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from longpole.analyze import analyze_run
from longpole.core import graph as core_graph
from longpole.core.analysis import critical_path, schedule, sizes, summary, timeline, utilization
from longpole.core.analysis import tests as core_tests
from longpole.graph import ExecutionGraph
from longpole.graphtypes import Edge, Node
from longpole.model import BuildHeader, PluginStatus, Tree
from longpole.paths import PathRoots, RootedPath
from longpole.plugins import engine
from longpole.plugins.api import Plugin
from longpole.report import Report
from longpole.run import (
    Command,
    EdgeKind,
    Frame,
    Output,
    Run,
    SessionKind,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
    TestDefinition,
)

BUILD = RootedPath(root="build", path=".")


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
    trace: Path | None = None,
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
        trace=trace,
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


HEADER = BuildHeader(
    build="2026-12-17_10-15-00.123",
    key="2026-12-17_10-14-00.0000_a1b2c3",
    tree=Tree(build_dir="/b", cmake_version="4.4.4", generator="Ninja"),
    source_dir="/s",
    source_root="/s",
    labels=(),
    tool_version="0",
)
"""The header of every hand-made run: a build of ``/b``, configured from ``/s``."""


def run_of(
    *commands: Command,
    targets: Sequence[Target] = (),
    edges: Sequence[TargetEdge] = (),
    tests: Sequence[TestDefinition] = (),
) -> Run:
    """A run of the commands, targets and tests, with :data:`HEADER` and its roots."""
    return Run(
        header=HEADER,
        roots=PathRoots(source=("/s",), build=("/b",)),
        sessions=(),
        targets=TargetGraph(nodes=tuple(targets), edges=tuple(edges)),
        commands=commands,
        tests=tuple(tests),
        warnings=(),
    )


@dataclass(frozen=True, kw_only=True)
class NodeEntry:
    """A node of the graph with its author and what plugins wrote on it.

    Attributes:
        node: The node.
        by: Id of the plugin that created it.
        ext: Plugin output, one key per plugin id.
    """

    node: Node
    by: str
    ext: dict[str, object]


@dataclass(frozen=True, kw_only=True)
class EdgeEntry:
    """An edge of the graph with its author and what plugins wrote on it.

    Attributes:
        edge: The edge.
        by: Id of the plugin that added it.
        ext: Plugin output, one key per plugin id.
    """

    edge: Edge
    by: str
    ext: dict[str, object]


@dataclass(frozen=True, kw_only=True)
class Graph:
    """A snapshot of the execution graph, for a test to compare.

    Attributes:
        nodes: Every node, sorted by id.
        edges: Every edge, sorted by type, then source, then target.
    """

    nodes: tuple[NodeEntry, ...]
    edges: tuple[EdgeEntry, ...]


def snapshot(graph: ExecutionGraph, types: Iterable[str]) -> Graph:
    """The nodes and edges of the given types, with their authors and ``ext``.

    Give the types the plugins declare in ``writes``: a plugin can add a node
    or an edge of those types only, so the snapshot holds the whole graph.
    """
    kinds = set(types)
    nodes = sorted((n for t in kinds for n in graph.nodes(t)), key=lambda node: node.id)
    edges = sorted(
        (e for t in kinds for e in graph.edges(t)),
        key=lambda edge: (edge.type, edge.source, edge.target),
    )
    return Graph(
        nodes=tuple(
            NodeEntry(node=node, by=graph.author(node.id), ext=graph.ext(node.id)) for node in nodes
        ),
        edges=tuple(
            EdgeEntry(edge=edge, by=graph.author(edge), ext=graph.ext(edge)) for edge in edges
        ),
    )


@dataclass(frozen=True, kw_only=True)
class Analysed:
    """What an in-memory analyze left.

    Attributes:
        graph: The graph the plugins built, as :func:`snapshot` gives it.
        report: The report, with one status per plugin.
    """

    graph: Graph
    report: Report


CORE: tuple[Plugin, ...] = (
    core_graph.PLUGIN,
    schedule.PLUGIN,
    critical_path.PLUGIN,
    summary.PLUGIN,
    sizes.PLUGIN,
    core_tests.PLUGIN,
    timeline.PLUGIN,
    utilization.PLUGIN,
)
"""The graph and analysis steps of the core, which every analyze runs."""

_CORE_IDS = frozenset(plugin.id for plugin in CORE)

_STEPS = {"graph": core_graph.ID, "schedule": schedule.ID}
"""The core steps that warn, by name."""


def analysed(run: Run, *plugins: Plugin, top: int = 10) -> Analysed:
    """Run the core and the plugins over the run in memory, as ``analyze`` will.

    The graph is built first, then the plugins run, then the analysis steps.
    :func:`longpole.plugins.engine.order` still checks the selection, so one
    it refuses fails the test.
    """
    checked = engine.order((*CORE, *plugins))
    chosen = [p for p in checked if p.id not in _CORE_IDS]
    steps = [p for p in checked if p.id in _CORE_IDS and p.id != core_graph.ID]
    ordered = [core_graph.PLUGIN, *chosen, *steps]
    analysis = analyze_run(run, ordered, top=top)
    types = (t for plugin in ordered for t in plugin.writes)
    return Analysed(graph=snapshot(analysis.graph, types), report=analysis.report)


def core_warnings(report: Report, step: Literal["graph", "schedule"]) -> tuple[str, ...]:
    """The warnings of one core step: building the graph or the schedule."""
    return next(s.warnings for s in report.plugins if s.id == _STEPS[step])


def core_failures(report: Report) -> list[PluginStatus]:
    """The core steps that did not end ``ok``; a test of a section expects none."""
    return [s for s in report.plugins if s.id in _CORE_IDS and s.status != "ok"]


def plugin_statuses(report: Report) -> tuple[PluginStatus, ...]:
    """The statuses of the plugins a test chose, in run order; the core is not among them."""
    return tuple(s for s in report.plugins if s.id not in _CORE_IDS)
