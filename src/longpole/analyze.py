"""Turning a run into a report: plugins build the execution graph, then write their findings.

Plugins of the enrich stage add nodes and edges through an
:class:`~longpole.plugins.api.EnrichContext`; plugins of the analyze stage then
read the same graph through an :class:`~longpole.plugins.api.AnalyzeContext`
and each write one section. Nothing is written to disk in between. Only this
module imports the graph, and only the ``analyze`` command imports this module,
so only ``analyze`` pays for ``networkx``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from longpole.graph import ExecutionGraph
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import (
    ANALYZE,
    ENRICH,
    AnalyzeContext,
    AnalyzeHook,
    EnrichContext,
    EnrichHook,
    Plugin,
)
from longpole.report import Report, ReportDraft
from longpole.run import Run


@dataclass(frozen=True, kw_only=True)
class Analysis:
    """What analyzing a run made.

    Attributes:
        report: The report of the build.
        graph: The graph the enrich plugins built, for a test to look at.
    """

    report: Report
    graph: ExecutionGraph


def analyze_run(run: Run, plugins: Sequence[Plugin], *, top: int) -> Analysis:
    """Build the graph of the run and make the report of its build.

    ``plugins`` must be in run order. A plugin that did not end ``ok`` in enrich
    does not analyze, and a plugin that requires one that did not end ``ok`` is
    skipped. A plugin that fails is recorded and what it added or wrote is
    removed; the report is still made. The report has the run's header and
    warnings, and one status per plugin that ran in either stage.
    """
    graph = ExecutionGraph(run)

    def enrich(plugin: EnrichHook) -> tuple[str, ...]:
        context = EnrichContext(plugin_id=plugin.id, run=run, _graph=graph)
        return plugin.enrich(context)

    # The engine also sees a hook that returned the wrong thing, which is a failure too.
    enriched = engine.run_stage(ENRICH, plugins, enrich, on_failure=graph.discard)
    draft = ReportDraft()

    def analyze(plugin: AnalyzeHook) -> tuple[str, ...]:
        context = AnalyzeContext(plugin_id=plugin.id, top=top, _graph=graph, _draft=draft)
        return plugin.analyze(context)

    prior = engine.prior_states(enriched)
    ready = [plugin for plugin in plugins if prior.get(plugin.id, "ok") == "ok"]
    analyzed = engine.run_stage(ANALYZE, ready, analyze, prior, on_failure=draft.discard)
    report = Report(
        header=run.header,
        sections=draft.sections(),
        plugins=_merged(plugins, (enriched, analyzed)),
        warnings=run.warnings,
    )
    return Analysis(report=report, graph=graph)


def _merged(
    plugins: Sequence[Plugin], stages: Sequence[Sequence[PluginStatus]]
) -> tuple[PluginStatus, ...]:
    """One status per plugin, in run order, from its statuses in each stage.

    The first status that is not ``ok`` decides how the plugin ended and why; the
    times are added up and the warnings kept in stage order. A plugin that ran in
    no stage gets no status.
    """
    merged: list[PluginStatus] = []
    for plugin in plugins:
        mine = [status for stage in stages for status in stage if status.id == plugin.id]
        if not mine:
            continue
        decisive = next((status for status in mine if status.status != "ok"), mine[0])
        merged.append(
            PluginStatus(
                id=plugin.id,
                version=decisive.version,
                status=decisive.status,
                elapsed_ms=sum(status.elapsed_ms for status in mine),
                message=decisive.message,
                warnings=tuple(warning for status in mine for warning in status.warnings),
            )
        )
    return tuple(merged)
