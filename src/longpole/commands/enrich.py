"""``longpole enrich``: build the execution graph of a run into ``enriched.json``.

The run is read from the store, the enrich plugins add to the graph, and the
result is written next to ``run.json`` as ``runs/<id>/enriched.json``,
replacing an earlier one. The run id goes to standard output, so a script can
pass it on.
"""

from __future__ import annotations

from longpole import output
from longpole.commands.options import DEFAULT_PLUGINS, DEFAULT_STORE, PluginMasks, StorePath
from longpole.enriched import ActionNode, Enriched, FileNode
from longpole.errors import UsageError
from longpole.plugins import engine
from longpole.plugins.api import ENRICH
from longpole.store import Store


def enrich(
    run: str = "latest",
    /,
    *,
    store: StorePath = DEFAULT_STORE,
    plugins: PluginMasks = DEFAULT_PLUGINS,
) -> int:
    """Enrich a run: group its commands into actions and link them into a graph.

    Read a stored run, let the enrich plugins build the execution graph and
    write it to runs/<id>/enriched.json. The run id goes to standard output
    and one status line to standard error. When an enrich plugin fails the
    file is still written, without that plugin's part, and the exit code is 1.

    Args:
        run: Run id or prefix, latest, latest~N, label:<name>, or a run directory in the store.
        store: Store to read the run from and write the result to.
        plugins: Plugins to run, as comma-separated glob masks.

    Raises:
        UnknownReferenceError: The reference names no single run.
        RunFormatError: The stored run.json is malformed.
        UsageError: A mask is malformed, the masks select no enrich plugin, or the run
            is a directory outside the store.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        OSError: The store cannot be written.
    """
    where = Store(store)
    chosen = engine.select(plugins, ENRICH)
    directory = where.resolve_run(run)
    if directory.resolve().parent != where.runs_dir.resolve():
        raise UsageError(f"run {run}: a run must be in the store {where.root}")
    # The graph library is heavy and capture runs on every build; only this command pays for it.
    from longpole.enrich import enrich_run

    result: Enriched = enrich_run(where.read_run(directory.name), chosen, store_root=where.root)
    where.write_enriched(directory.name, result)
    output.stdout(directory.name)
    nodes = [entry.node for entry in result.graph.nodes]
    count = len(result.warnings) + sum(len(status.warnings) for status in result.plugins)
    waits = sum(e.edge.type == "waited_for" for e in result.graph.edges)
    output.stderr(
        f"longpole: enriched {directory.name}: "
        f"{sum(isinstance(n, ActionNode) for n in nodes)} actions, "
        f"{sum(isinstance(n, FileNode) for n in nodes)} files, "
        f"{waits} wait{'s' if waits != 1 else ''}, "
        f"{count} warning{'s' if count != 1 else ''}"
    )
    bad = [status for status in result.plugins if status.status != "ok"]
    for status in bad:
        output.stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if bad else 0
