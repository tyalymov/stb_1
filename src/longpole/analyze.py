"""Turning a run into a report: plugins build the execution graph, then write their findings.

Plugins of the enrich stage add nodes and edges through an
:class:`~longpole.plugins.api.EnrichContext`; plugins of the analyze stage then
read the same graph through an :class:`~longpole.plugins.api.AnalyzeContext`
and each write one section. Nothing is written to disk in between. Only this
module imports the graph, and only the ``analyze`` command imports this module,
so only ``analyze`` pays for ``networkx``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial

from longpole.graph import ExecutionGraph
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import (
    AnalyzeContext,
    AnalyzeHook,
    EnrichContext,
    EnrichHook,
    Plugin,
    Stage,
)
from longpole.report import Report, ReportDraft
from longpole.run import Run

_Broken = dict[str, tuple[str, str]]
"""Data types that are missing or incomplete, each with the plugin that did not write it
and the failure that goes back to."""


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

    ``plugins`` must be in the order :func:`longpole.plugins.engine.order`
    gives; nothing here checks it again. Every enrich hook runs, then every
    analyze hook. A plugin that fails is recorded and what it wrote in that
    stage is removed; a plugin that did not end ``ok`` in enrich does not
    analyze. A plugin that reads a type written by a plugin that failed or was
    skipped is skipped, and so on down the chain. The report is still made: the
    run's header and warnings, and one status per plugin that has either hook.
    """
    graph = ExecutionGraph(run)
    draft = ReportDraft()
    broken: _Broken = {}
    enriched: list[PluginStatus] = []
    for plugin in plugins:
        if not isinstance(plugin, EnrichHook):
            continue
        context = EnrichContext(plugin_id=plugin.id, run=run, _graph=graph)
        status = _run_or_skip("enrich", plugin, partial(plugin.enrich, context), broken)
        if status.status == "failed":
            graph.discard(plugin.id)
        enriched.append(status)
    not_ok = {status.id for status in enriched if status.status != "ok"}
    analyzed: list[PluginStatus] = []
    for plugin in plugins:
        if not isinstance(plugin, AnalyzeHook) or plugin.id in not_ok:
            continue
        context = AnalyzeContext(plugin_id=plugin.id, top=top, _graph=graph, _draft=draft)
        status = _run_or_skip("analyze", plugin, partial(plugin.analyze, context), broken)
        if status.status == "failed":
            draft.discard(plugin.id)
        analyzed.append(status)
    report = Report(
        header=run.header,
        sections=draft.sections(),
        plugins=_merged(plugins, (enriched, analyzed)),
        warnings=run.warnings,
    )
    return Analysis(report=report, graph=graph)


def _run_or_skip(
    stage: Stage,
    plugin: EnrichHook | AnalyzeHook,
    call: Callable[[], tuple[str, ...]],
    broken: _Broken,
) -> PluginStatus:
    """Run the hook, or skip it when a type it reads is in ``broken``; add what it leaves out.

    A plugin that did not end ``ok`` leaves out what it writes in this stage:
    in enrich everything it declares, since its analyze hook will not run
    either; in analyze only its section, since its part of the graph stays.
    """
    # A type whose writer failed itself is named before one a skip left out.
    blocking = sorted(
        (type_ for type_ in plugin.reads if type_ in broken),
        key=lambda type_: (broken[type_][0] != broken[type_][1], type_),
    )
    if blocking:
        writer, root = broken[blocking[0]]
        why = f'needs "{blocking[0]}" from {writer}, which ' + (
            "failed" if writer == root else f"was skipped because {root} failed"
        )
        status = engine.skipped(stage, plugin, why)
    else:
        root = plugin.id
        status = engine.run(stage, plugin, call)
    if status.status != "ok":
        lost = plugin.writes if stage == "enrich" else (f"section:{plugin.id}",)
        for type_ in lost:
            broken.setdefault(type_, (plugin.id, root))
    return status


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
