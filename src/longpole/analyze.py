"""Turning a run into a report: plugins build the execution graph and write their findings.

Each plugin with the analyze hook gets an
:class:`~longpole.plugins.api.AnalyzeContext` over one graph: it reads what
earlier plugins added, adds its own part and writes its section. Nothing is
written to disk in between. Only this module imports the graph, and only the
``analyze`` command imports this module, so only ``analyze`` pays for
``networkx``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import partial

from longpole.errors import PluginError
from longpole.graph import ExecutionGraph
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import AnalyzeContext, AnalyzeHook
from longpole.report import Report, ReportDraft
from longpole.run import Run


@dataclass(frozen=True, kw_only=True)
class Analysis:
    """What analyzing a run made.

    Attributes:
        report: The report of the build.
        graph: The graph the plugins built, for a test to look at.
    """

    report: Report
    graph: ExecutionGraph


@dataclass(frozen=True, kw_only=True)
class _Missing:
    """A data type that is missing or incomplete because a writer of it did not end ``ok``.

    Attributes:
        type: The data type.
        writer: The writer that failed or was skipped.
        root: The plugin whose failure it goes back to: ``writer`` if it failed.
    """

    type: str
    writer: str
    root: str


def analyze_run(run: Run, plugins: Sequence[AnalyzeHook], *, top: int) -> Analysis:
    """Build the graph of the run and make the report of its build.

    ``plugins`` must be what :func:`longpole.plugins.engine.order` gives;
    nothing here checks the order again. Each plugin's context holds it to
    its ``reads`` and ``writes``. A plugin that fails is recorded, and what it
    added to the graph, its ``ext`` and its section are removed before the
    next one runs. A plugin that reads a type written by a plugin that
    failed or was skipped is skipped, and so on down the chain. The report is
    still made: the run's header and warnings, and one status per plugin, in
    run order.
    """
    # Plugins root many paths, such as every header of every compile trace, and
    # resolving each one through symlinks would ask the file system.
    graph = ExecutionGraph(replace(run, roots=replace(run.roots, resolve=False)))
    draft = ReportDraft()
    missing: dict[str, _Missing] = {}
    statuses: list[PluginStatus] = []
    for plugin in plugins:
        blocker = _blocker(plugin.reads, missing)
        if blocker is None:
            status = engine.run("analyze", plugin, partial(_analyze, plugin, graph, draft, top))
            root = plugin.id
        else:
            root = blocker.root
            cause = "failed" if blocker.writer == root else f"was skipped because {root} failed"
            why = f'needs "{blocker.type}" from {blocker.writer}, which {cause}'
            status = engine.skipped(plugin, why)
        if status.status == "failed":
            graph.discard(plugin.id)
            draft.discard(plugin.id)
        if status.status != "ok":
            for type_ in plugin.writes:
                missing.setdefault(type_, _Missing(type=type_, writer=plugin.id, root=root))
        statuses.append(status)
    report = Report(
        header=run.header,
        sections=draft.sections(),
        plugins=tuple(statuses),
        warnings=run.warnings,
    )
    return Analysis(report=report, graph=graph)


def _blocker(reads: Sequence[str], missing: dict[str, _Missing]) -> _Missing | None:
    """The first type in ``reads`` that is missing, or ``None`` if the plugin can run."""
    return next((missing[type_] for type_ in reads if type_ in missing), None)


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
        _reads=plugin.reads,
        _writes=plugin.writes,
        _violations=violations,
    )
    warnings = plugin.analyze(context)
    if violations:
        raise PluginError(violations[0])
    section = f"section:{plugin.id}"
    if section in plugin.writes and draft.section(plugin.id) is None:
        raise PluginError(f"plugin {plugin.id} declares {section} in writes but wrote no section")
    return warnings
