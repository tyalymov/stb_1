"""Turning a run into a report database: facts, the core, the plugins, the schedule.

:func:`write_report` writes a new report next to its destination, in a fixed
order: the facts of the run (:func:`longpole.facts.write_facts`), the graph of
the core (:func:`longpole.core.build`), the ``enrich`` hook of each selected
plugin in id order, then the waits (:func:`longpole.core.schedule.add_waits`). Only a
complete report is renamed into place, so a reader never sees half of one.

Each plugin runs inside a savepoint. When it fails, everything it wrote is
rolled back, and its row in ``plugins`` says ``failed`` with the reason. The
core is not a plugin: an error in it is a bug of longpole, and it leaves no
report at all.

Example, the sample pass of a store with the plugins ``acme.probe`` and
``acme.boom``, whose hook raises ``RuntimeError("boom")``:

    statuses = write_report(run, plugins, Path("report.db"))
    [(s.id, s.status, s.message) for s in statuses]
    # [("acme.boom", "failed", "RuntimeError: boom"), ("acme.probe", "ok", None)]
    conn = database.open_read_only(Path("report.db"))
    database.read(conn, "SELECT name, status FROM plugins ORDER BY id").rows
    # [("acme.boom", "failed"), ("acme.probe", "ok")]
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

from longpole import core, database
from longpole.core import schedule
from longpole.database import Connection
from longpole.facts import write_facts
from longpole.model import PluginStatus
from longpole.paths import PathRoots
from longpole.plugins.api import EnrichContext, Plugin
from longpole.run import Run

log = logging.getLogger(__name__)


def write_report(run: Run, plugins: Sequence[Plugin], output: Path) -> tuple[PluginStatus, ...]:
    """Write the report of the run to ``output``, over a file there; return how each plugin ended.

    The report is built in a temporary file in the directory of ``output``,
    which is made if missing, and renamed over ``output`` at the end. When a
    step of the facts or of the core raises, the temporary file is removed,
    ``output`` is as it was, and the error goes on. Each warning of the graph
    and the schedule is logged; reading the store logs its own warnings and
    the plugin engine those of plugins.

    Raises:
        OSError: The directory of ``output`` cannot be written.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{output.name}.{uuid.uuid4().hex}.tmp")
    try:
        conn = database.create(temporary)
        try:
            write_facts(conn, run)
            core.build(conn)
            # Plugins root many paths, such as every header of every compile trace, and
            # resolving each one through symlinks would ask the file system.
            roots = replace(run.roots, resolve=False)
            traces = {c.id: c.trace for c in run.commands if c.trace is not None}
            statuses = tuple(
                _run_plugin(conn, plugin, roots, traces)
                for plugin in sorted(plugins, key=lambda p: p.id)
            )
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
    return statuses


def add_plugin_row(conn: Connection, plugin_id: str, version: str) -> None:
    """Write the ``plugins`` row of a plugin about to run, ``failed`` until it ends well."""
    conn.execute(
        "INSERT INTO plugins (name, version, status, elapsed_ms, message)"
        " VALUES (?, ?, 'failed', 0, 'did not finish')",
        (plugin_id, version),
    )


def _run_plugin(
    conn: Connection, plugin: Plugin, roots: PathRoots, traces: dict[str, Path]
) -> PluginStatus:
    """Run one plugin's enrich hook, keep what it wrote only if it ended well, and record it.

    Raising, exiting or returning anything but a tuple of strings marks the
    plugin failed: one plugin failing must not stop the others. The
    ``plugins`` row is written first, since the nodes and edges the plugin
    makes point at it as their author. Warnings and the failure are logged.
    """
    add_plugin_row(conn, plugin.id, plugin.version)
    context = EnrichContext(plugin.id, conn, roots=roots, traces=traces)
    started = time.monotonic()
    warnings: tuple[str, ...] = ()
    message: str | None = None
    try:
        # The result is checked inside the savepoint, so a hook that returns what
        # is not a tuple of warnings leaves nothing either.
        with database.savepoint(conn):
            warnings = _warnings(plugin.enrich(context))
    except (Exception, SystemExit) as exc:  # a plugin failing is data for the report
        message = f"{type(exc).__name__}: {exc}"
    status = PluginStatus(
        id=plugin.id,
        version=plugin.version,
        status="ok" if message is None else "failed",
        elapsed_ms=round((time.monotonic() - started) * 1000),
        message=message,
        warnings=warnings,
    )
    for warning in warnings:
        log.warning("%s: %s", plugin.id, warning)
    if message is not None:
        log.error("%s failed in enrich: %s", plugin.id, message)
    with database.transaction(conn):
        conn.execute(
            "UPDATE plugins SET status = ?, elapsed_ms = ?, message = ? WHERE name = ?",
            (status.status, status.elapsed_ms, status.message, plugin.id),
        )
        conn.executemany(
            "INSERT INTO warnings (source, plugin_id, text)"
            " SELECT 'plugin', id, ? FROM plugins WHERE name = ?",
            [(warning, plugin.id) for warning in status.warnings],
        )
    return status


def _warnings(result: object) -> tuple[str, ...]:
    """The warnings a hook returned; plugin code is untyped at runtime, so look.

    Raises:
        TypeError: The result is not a tuple of strings.
    """
    kind = type(result).__name__
    items = cast("tuple[object, ...]", result) if isinstance(result, tuple) else None
    if items is not None and all(isinstance(item, str) for item in items):
        return cast("tuple[str, ...]", items)
    raise TypeError(f"enrich hook returned {kind}, not a tuple of warnings")
