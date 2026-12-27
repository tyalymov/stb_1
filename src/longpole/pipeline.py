"""A run turned into a report database, by the stages in ``docs/graph.md``."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from longpole import core, database
from longpole.core import schedule
from longpole.database import Connection
from longpole.facts import write_facts
from longpole.paths import PathRoots
from longpole.plugins.api import EnrichContext, Plugin
from longpole.run import Run

log = logging.getLogger(__name__)


def write_report(run: Run, plugins: Sequence[Plugin], output: Path) -> dict[str, str]:
    """Write the report of the run over ``output``; return failures by plugin id.

    Only a complete report is renamed into place: when a step of the facts or of
    the core raises, ``output`` stays as it was.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{output.name}.{uuid.uuid4().hex}.tmp")
    try:
        conn = database.create(temporary, build=run.header.build, key=run.header.key)
        try:
            write_facts(conn, run)
            core.build(conn)
            traces = {c.id: c.trace for c in run.commands if c.trace is not None}
            failures: dict[str, str] = {}
            for plugin in sorted(plugins, key=lambda p: p.id):
                if message := _run_plugin(conn, plugin, run.roots, traces):
                    failures[plugin.id] = message
            schedule.add_waits(conn)
            for (text,) in conn.execute(
                "SELECT text FROM warnings WHERE source IN ('graph', 'schedule') ORDER BY id"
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
    conn: Connection, plugin: Plugin, roots: PathRoots, traces: dict[str, Path]
) -> str | None:
    """Run one plugin's enrich hook, keep what it wrote only if it ended well, and record it.

    Raising, exiting or returning anything but a tuple of non-empty strings that
    SQLite can store marks the plugin failed: one plugin failing must not stop the
    others. The ``plugins`` row is written first, since the nodes and edges the
    plugin makes point at it as their author. Its warnings are logged. Why it
    failed is returned, for ``report`` to print.
    """
    (author,) = conn.execute(
        "INSERT INTO plugins (name, version, status, elapsed_ms, message)"
        " VALUES (?, ?, 'failed', 0, 'did not finish') RETURNING id",
        (plugin.id, plugin.version),
    ).fetchone()
    context = EnrichContext(plugin.id, author, conn, roots=roots, traces=traces)
    started = time.monotonic()
    message: str | None = None
    try:
        # The warnings are checked and written inside the savepoint, so a result
        # that cannot be stored leaves nothing either.
        with database.savepoint(conn):
            warnings = _warnings(plugin.enrich(context))
            conn.executemany(
                "INSERT INTO warnings (source, plugin_id, text) VALUES ('plugin', ?, ?)",
                [(author, warning) for warning in warnings],
            )
    except (Exception, SystemExit) as exc:  # a plugin failing is data for the report
        # SQLite refuses an unpaired surrogate, which a file name in the message can hold.
        text = f"{type(exc).__name__}: {exc}"
        message = text.encode(errors="backslashreplace").decode()
        warnings = ()
    status = "ok" if message is None else "failed"
    elapsed_ms = round((time.monotonic() - started) * 1000)
    for warning in warnings:
        log.warning("%s: %s", plugin.id, warning)
    conn.execute(
        "UPDATE plugins SET status = ?, elapsed_ms = ?, message = ? WHERE id = ?",
        (status, elapsed_ms, message, author),
    )
    return message


def _warnings(result: object) -> tuple[str, ...]:
    """The warnings a hook returned; plugin code is untyped at runtime, so look."""
    kind = type(result).__name__
    items = cast("tuple[object, ...]", result) if isinstance(result, tuple) else None
    if items is not None and all(isinstance(item, str) and item for item in items):
        return cast("tuple[str, ...]", items)
    raise TypeError(f"enrich hook returned {kind}, not a tuple of non-empty strings")
