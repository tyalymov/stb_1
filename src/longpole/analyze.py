"""Turning a run into a report: the core builds the graph, plugins add to it, the core analyses it.

The order is fixed. :func:`longpole.core.graph.build` makes the graph of the
run; then each selected plugin with the enrich hook, in id order, gets an
:class:`~longpole.plugins.api.EnrichContext` over a copy of that graph and
fills it, and the copy replaces the graph if the plugin ends without an
error; then :func:`longpole.core.analysis.run` adds the waits and writes the
sections. Nothing is written to disk in between. Only this module imports the
graph, and only the ``analyze`` command imports this module, so only
``analyze`` pays for ``networkx``.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import partial

from longpole.core import analysis
from longpole.core import graph as core_graph
from longpole.graph import ExecutionGraph
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import EnrichContext, EnrichHook
from longpole.report import Report
from longpole.run import Run

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class Analysis:
    """What analyzing a run made.

    Attributes:
        report: The report of the build.
        graph: The graph the core and the plugins built. Only tests read it.
    """

    report: Report
    graph: ExecutionGraph


def analyze_run(run: Run, plugins: Sequence[EnrichHook], *, top: int) -> Analysis:
    """Build the graph of the run, let the plugins fill it, and make the report of its build.

    The plugins run in id order, each on a copy of the graph. The copy of a
    plugin that ends without an error becomes the graph the next one gets; a
    plugin that fails is recorded, and nothing it wrote is kept. ``top`` is
    the rows of each list in a section. The report has the run's warnings and the core's, each core
    warning after the name of its step, and one status per plugin. The core is
    not a plugin and has no status: an error in a core step is a bug of
    longpole, and it propagates, so there is no report.
    """
    # Plugins root many paths, such as every header of every compile trace, and
    # resolving each one through symlinks would ask the file system.
    graph = ExecutionGraph(replace(run, roots=replace(run.roots, resolve=False)))
    graph_warnings = core_graph.build(graph)
    statuses: list[PluginStatus] = []
    for plugin in sorted(plugins, key=lambda p: p.id):
        staged = graph.copy()
        context = EnrichContext(plugin_id=plugin.id, _graph=staged)
        status = engine.run("enrich", plugin, partial(plugin.enrich, context))
        if status.status == "ok":
            graph = staged
        statuses.append(status)
    sections, analysis_warnings = analysis.run(graph, top=top)
    core_warnings = (*graph_warnings, *analysis_warnings)
    for warning in core_warnings:
        log.warning("%s", warning)
    report = Report(
        header=run.header,
        sections=sections,
        plugins=tuple(statuses),
        warnings=(*run.warnings, *core_warnings),
    )
    return Analysis(report=report, graph=graph)
