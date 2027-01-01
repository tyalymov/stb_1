"""A run turned into a report database, by the stages in ``docs/graph.md``."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from longpole import database
from longpole.core import schedule
from longpole.core.actions import add_actions, add_targets
from longpole.core.edges import add_edges
from longpole.database import Connection
from longpole.facts import write_facts
from longpole.paths import PathRoots
from longpole.plugins.api import EnrichContext, Plugin
from longpole.run import Run

log = logging.getLogger(__name__)


def write_report(run: Run, plugins: Mapping[str, Plugin], output: Path) -> dict[str, str]:
    """Returns the failures by plugin id. When the facts or the core raise, output is as it was."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{output.name}.{uuid.uuid4().hex}.tmp")
    try:
        conn = database.create(temporary, build=run.build, key=run.key, tree=run.tree)
        try:
            write_facts(conn, run)
            with database.savepoint(conn):
                add_actions(conn)
                add_targets(conn)
                add_edges(conn)
            traces = {c.id: c.trace for c in run.commands if c.trace is not None}
            failures: dict[str, str] = {}
            for name, plugin in sorted(plugins.items()):
                if message := _run_plugin(conn, name, plugin, run.roots, traces):
                    failures[name] = message
            schedule.add_waits(conn)
            for (text,) in conn.execute(
                "SELECT COALESCE(s.operation || ': ', p.name || ': ', '') || w.text"
                " FROM warnings w LEFT JOIN sessions s ON s.id = w.session_id"
                " LEFT JOIN plugins p ON p.id = w.plugin_id ORDER BY w.id"
            ):
                log.warning("%s", text)
        finally:
            conn.close()
        temporary.replace(output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return failures


def _run_plugin(
    conn: Connection, name: str, plugin: Plugin, roots: PathRoots, traces: dict[str, Path]
) -> str | None:
    """Run one plugin's enrich hook, keep what it wrote only if it ended well, and record it.

    The ``plugins`` row is written first, since the nodes and edges the plugin
    makes point at it as their author. Why the plugin failed is returned.
    """
    inserted = conn.execute(
        "INSERT INTO plugins (name, version, status, elapsed_ms, message)"
        " VALUES (?, ?, 'failed', 0, 'did not finish')",
        (name, plugin.version),
    )
    author = cast("int", inserted.lastrowid)
    context = EnrichContext(name, author, conn, roots=roots, traces=traces)
    started = time.monotonic()
    message: str | None = None
    try:
        # The warnings are written inside the savepoint, so a result that cannot be
        # stored leaves nothing either.
        with database.savepoint(conn):
            conn.executemany(
                "INSERT INTO warnings (source, plugin_id, text) VALUES ('plugin', ?, ?)",
                [(author, warning) for warning in plugin.enrich(context)],
            )
    except Exception as exc:  # a plugin failing is data for the report
        message = f"{type(exc).__name__}: {exc}"
    status = "ok" if message is None else "failed"
    elapsed_ms = round((time.monotonic() - started) * 1000)
    conn.execute(
        "UPDATE plugins SET status = ?, elapsed_ms = ?, message = ? WHERE id = ?",
        (status, elapsed_ms, message, author),
    )
    return message
