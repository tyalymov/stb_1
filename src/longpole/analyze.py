"""Turning an enriched run into a report: the findings, written by plugins.

Plugins of the analyze stage read the execution graph through an
:class:`~longpole.plugins.api.AnalyzeContext` and each write one section. Only
this module and :mod:`longpole.enrich` import the graph, so only they pay for
``networkx``.
"""

from __future__ import annotations

from collections.abc import Sequence

from longpole.enriched import Enriched
from longpole.graph import ExecutionGraph
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, ASSEMBLE, ENRICH, AnalyzeContext, AnalyzeHook, Plugin
from longpole.report import Report, ReportDraft


def analyze_run(enriched: Enriched, plugins: Sequence[Plugin], *, top: int) -> Report:
    """Run the analyze plugins over an enriched run and collect their sections.

    ``plugins`` must be in run order and hold the whole selection, so that a
    plugin without the analyze hook still counts as a requirement. A plugin
    that fails, or is skipped because one it requires did not end ``ok`` (here,
    in enrich or in assemble), is recorded in ``plugins`` and its section is
    left out; the report is still made. A plugin that enrich did not run at
    all, such as one left out of ``--plugins`` then, counts as skipped.
    """
    graph = ExecutionGraph.load(enriched)
    draft = ReportDraft()

    def invoke(plugin: AnalyzeHook) -> tuple[str, ...]:
        context = AnalyzeContext(
            plugin_id=plugin.id, enriched=enriched, top=top, _graph=graph, _draft=draft
        )
        return plugin.analyze(context)

    prior = engine.prior_states(
        [(ASSEMBLE, enriched.assemble.plugins), (ENRICH, enriched.plugins)], plugins
    )
    statuses = engine.run_stage(ANALYZE, plugins, invoke, prior, on_failure=draft.discard)
    return Report(run=enriched.run, sections=draft.sections(), plugins=statuses, warnings=())
