"""Turning a run into a report: the core builds the graph and analyses it.

The order is fixed. :func:`longpole.core.graph.build` makes the graph of the
run, then :func:`longpole.core.analysis.run` adds the waits and writes the
sections. Nothing is written to disk in between. Plugins run only in
``longpole report``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from longpole.core import analysis
from longpole.core import graph as core_graph
from longpole.graph import ExecutionGraph
from longpole.report import Report
from longpole.run import Run, capture_warnings

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class Analysis:
    """What analyzing a run made.

    Attributes:
        report: The report of the build.
        graph: The graph the core built. Only tests read it.
    """

    report: Report
    graph: ExecutionGraph


def analyze_run(run: Run, *, top: int) -> Analysis:
    """Build the graph of the run and make the report of its build.

    ``top`` is the rows of each list in a section. The report has the capture
    warnings of the sessions, the run's warnings and the core's, each core
    warning after the name of its step, and no plugin status. An error in a
    core step is a bug of longpole, and it propagates, so there is no report.
    """
    graph = ExecutionGraph(run)
    graph_warnings = core_graph.build(graph)
    sections, analysis_warnings = analysis.run(graph, top=top)
    core_warnings = (*graph_warnings, *analysis_warnings)
    for warning in core_warnings:
        log.warning("%s", warning)
    report = Report(
        header=run.header,
        sections=sections,
        plugins=(),
        warnings=(*capture_warnings(run.sessions), *run.warnings, *core_warnings),
    )
    return Analysis(report=report, graph=graph)
