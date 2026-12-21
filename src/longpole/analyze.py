"""Turning a run into a report: plugins build the execution graph and write their findings.

Each plugin with the analyze hook gets an
:class:`~longpole.plugins.api.AnalyzeContext` over one graph: it reads what
earlier plugins added, adds its own part and writes its section. Nothing is
written to disk in between. Only this module imports the graph, and only the
``analyze`` command imports this module, so only ``analyze`` pays for
``networkx``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial

from longpole.errors import PluginError
from longpole.graph import ExecutionGraph
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import AnalyzeContext, AnalyzeHook, Plugin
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
        graph: The graph the plugins built, for a test to look at.
    """

    report: Report
    graph: ExecutionGraph


def analyze_run(run: Run, plugins: Sequence[Plugin], *, top: int) -> Analysis:
    """Build the graph of the run and make the report of its build.

    ``plugins`` must be in the order :func:`longpole.plugins.engine.order`
    gives; nothing here checks it again. Each plugin's context holds it to
    its ``reads`` and ``writes``. A plugin that fails is recorded, and what it
    added to the graph, its ``ext`` and its section are removed before the
    next one runs. A plugin that reads a type written by a plugin that
    failed or was skipped is skipped, and so on down the chain. The report is
    still made: the run's header and warnings, and one status per plugin with
    the analyze hook, in run order.
    """
    # Plugins root many paths, such as every header of every compile trace, and
    # resolving each one through symlinks would ask the file system.
    graph = ExecutionGraph(replace(run, roots=replace(run.roots, resolve=False)))
    draft = ReportDraft()
    broken: _Broken = {}
    statuses: list[PluginStatus] = []
    for plugin in plugins:
        if not isinstance(plugin, AnalyzeHook):
            continue
        status, root = _run_or_skip(plugin, partial(_analyze, plugin, graph, draft, top), broken)
        if status.status == "failed":
            graph.discard(plugin.id)
            draft.discard(plugin.id)
        if status.status != "ok":
            for type_ in plugin.writes:
                broken.setdefault(type_, (plugin.id, root))
        statuses.append(status)
    report = Report(
        header=run.header,
        sections=draft.sections(),
        plugins=tuple(statuses),
        warnings=run.warnings,
    )
    return Analysis(report=report, graph=graph)


def _analyze(
    plugin: AnalyzeHook, graph: ExecutionGraph, draft: ReportDraft, top: int
) -> tuple[str, ...]:
    """Call the hook with a context held to the plugin's declarations, then check how it ended.

    Raises:
        PluginError: The plugin made a call outside its declarations, even one
            whose error it caught, or declares its section and wrote none.
    """
    violations: list[str] = []
    context = AnalyzeContext(
        plugin_id=plugin.id,
        top=top,
        _graph=graph,
        _draft=draft,
        _reads=frozenset(plugin.reads),
        _writes=frozenset(plugin.writes),
        _violations=violations,
    )
    warnings = plugin.analyze(context)
    if violations:
        raise PluginError(violations[0])
    section = f"section:{plugin.id}"
    if section in plugin.writes and draft.section(plugin.id) is None:
        raise PluginError(f"plugin {plugin.id} declares {section} in writes but wrote no section")
    return warnings


def _run_or_skip(
    plugin: AnalyzeHook,
    call: Callable[[], tuple[str, ...]],
    broken: _Broken,
) -> tuple[PluginStatus, str]:
    """Run the hook, or skip it when a type it reads is in ``broken``.

    Also returns the plugin whose failure is the root of a status that is not
    ``ok``: the plugin itself when it ran.
    """
    # A type whose writer failed itself is named before one a skip left out.
    blocking = sorted(
        (type_ for type_ in plugin.reads if type_ in broken),
        key=lambda type_: (broken[type_][0] != broken[type_][1], type_),
    )
    if not blocking:
        return engine.run("analyze", plugin, call), plugin.id
    writer, root = broken[blocking[0]]
    why = f'needs "{blocking[0]}" from {writer}, which ' + (
        "failed" if writer == root else f"was skipped because {root} failed"
    )
    return engine.skipped("analyze", plugin, why), root
