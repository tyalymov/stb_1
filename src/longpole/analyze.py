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
from longpole.model import BuildHeader, PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, AnalyzeContext, AnalyzeHook, Plugin
from longpole.report import Report, ReportDraft


def analyze_run(
    enriched: Enriched, plugins: Sequence[Plugin], *, top: int, header: BuildHeader
) -> Report:
    """Run the analyze plugins over an enriched run and make the report of the build.

    ``plugins`` must be in run order. A plugin that did not end ``ok`` in assemble
    or enrich does not analyze, and a plugin that requires one that did not end
    ``ok`` is skipped. A plugin that fails here is recorded and its section left
    out; the report is still made. The report has one status per plugin that ran
    in any of the three stages, and the warnings of assemble and enrich.
    """
    graph = ExecutionGraph.load(enriched)
    draft = ReportDraft()

    def invoke(plugin: AnalyzeHook) -> tuple[str, ...]:
        context = AnalyzeContext(plugin_id=plugin.id, top=top, _graph=graph, _draft=draft)
        return plugin.analyze(context)

    earlier = (enriched.assemble.plugins, enriched.plugins)
    prior = engine.prior_states(*earlier)
    ready = [plugin for plugin in plugins if prior.get(plugin.id, "ok") == "ok"]
    statuses = engine.run_stage(ANALYZE, ready, invoke, prior, on_failure=draft.discard)
    return Report(
        header=header,
        sections=draft.sections(),
        plugins=_merged(plugins, (*earlier, statuses)),
        warnings=(*enriched.assemble.warnings, *enriched.warnings),
    )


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
