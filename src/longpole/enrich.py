"""Turning a run into an enriched run: the execution graph, built by plugins.

Plugins of the enrich stage add nodes and edges through an
:class:`~longpole.plugins.api.EnrichContext`. Only this module imports the
graph, so only an enrich pays for ``networkx``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from longpole.enriched import Enriched, StageLog
from longpole.graph import ExecutionGraph
from longpole.model import PluginState
from longpole.plugins import engine
from longpole.plugins.api import ENRICH, EnrichContext, EnrichHook, Plugin
from longpole.run import Run


def enrich_run(run: Run, plugins: Sequence[Plugin], *, store_root: Path) -> Enriched:
    """Run the enrich plugins over a run and collect what they built.

    ``plugins`` must be in run order. A plugin that fails, or is skipped
    because one it requires failed (here, or in assemble), is recorded in
    ``plugins`` and what it added is removed; the result is still made.
    """
    graph = ExecutionGraph(run)

    def invoke(plugin: EnrichHook) -> tuple[str, ...]:
        context = EnrichContext(plugin_id=plugin.id, run=run, store_root=store_root, _graph=graph)
        return plugin.enrich(context)

    prior: dict[str, PluginState] = {status.id: status.status for status in run.plugins}
    statuses = engine.run_stage(ENRICH, plugins, invoke, prior)
    # A failure is also a hook that returned the wrong thing, which only the engine sees.
    for status in statuses:
        if status.status != "ok":
            graph.discard(status.id)
    warnings = ("run has no target graph",) if run.commands and not run.targets.nodes else ()
    return Enriched(
        run=run.run,
        sessions=run.sessions,
        targets=run.targets,
        tests=run.tests,
        commands=run.commands,
        attachments=run.attachments,
        ext=run.ext,
        assemble=StageLog(plugins=run.plugins, warnings=run.warnings),
        graph=graph.freeze(),
        plugins=statuses,
        warnings=warnings,
    )
