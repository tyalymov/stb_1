"""Turning an enriched run into a report: the findings, written by plugins.

Plugins of the analyze stage read the execution graph through an
:class:`~longpole.plugins.api.AnalyzeContext` and each write one section. Only
this module and :mod:`longpole.enrich` import the graph, so only they pay for
``networkx``.
"""

from __future__ import annotations

from collections.abc import Sequence

from longpole.enriched import Enriched, StageLog
from longpole.graph import ExecutionGraph
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, AnalyzeContext, AnalyzeHook, Plugin
from longpole.report import Report, ReportDraft


def analyze_run(enriched: Enriched, plugins: Sequence[Plugin], *, top: int) -> Report:
    """Run the analyze plugins over an enriched run and collect their sections.

    ``plugins`` must be in run order. A plugin that fails, or is skipped
    because a requirement is not met, is recorded in ``plugins`` and its
    section is left out; the report is still made. A required plugin without
    the analyze hook must be recorded ``ok`` by enrich or assemble, so one that
    enrich did not run, such as one left out of ``--plugins`` then, skips its
    dependents. The report carries those two status tables on, for export.
    """
    graph = ExecutionGraph.load(enriched)
    draft = ReportDraft()

    def invoke(plugin: AnalyzeHook) -> tuple[str, ...]:
        context = AnalyzeContext(
            plugin_id=plugin.id, enriched=enriched, top=top, _graph=graph, _draft=draft
        )
        return plugin.analyze(context)

    prior = engine.prior_states(enriched.assemble.plugins, enriched.plugins)
    statuses = engine.run_stage(ANALYZE, plugins, invoke, prior, on_failure=draft.discard)
    return Report(
        run=enriched.run,
        sections=draft.sections(),
        assemble=enriched.assemble,
        enrich=StageLog(plugins=enriched.plugins, warnings=enriched.warnings),
        plugins=statuses,
        warnings=(),
    )
