"""``longpole export``: render a stored report in a format another tool reads.

Export reads the ``report.json`` of a build and nothing else. Each format is a flag with a
destination path, so one invocation can write several files; a destination of
``-`` sends that format to standard output. With no flag the terminal
rendering is printed, which shows an old report without analyzing it again.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import output
from longpole.commands.options import DEFAULT_PLUGIN_MASKS, DEFAULT_STORE, PluginMasks, StorePath
from longpole.errors import UsageError
from longpole.export import export_report
from longpole.plugins import engine, registry
from longpole.plugins.api import ExportHook
from longpole.store import Store

log = logging.getLogger(__name__)

STDOUT = "-"


def export(
    build: str = "latest",
    /,
    *,
    store: StorePath = DEFAULT_STORE,
    plugins: PluginMasks = DEFAULT_PLUGIN_MASKS,
    perfetto: Annotated[str | None, Parameter(metavar="PATH", allow_leading_hyphen=True)] = None,
    markdown: Annotated[str | None, Parameter(metavar="PATH", allow_leading_hyphen=True)] = None,
) -> int:
    """Render a report: a Perfetto trace, a Markdown snapshot, or tables for a terminal.

    Read the report of a build (run longpole analyze first) and let the export
    plugins draw it. --perfetto writes a Chrome JSON trace that ui.perfetto.dev
    opens directly; --markdown writes a snapshot for a CI job summary or check
    run. With neither, the terminal tables are printed. Only the plugins that
    draw a requested format count: when one fails the other formats are still
    written, and the exit code is 1.

    Args:
        build: Build whose report to draw: latest, latest~N, label:<name> or a prefix
            of its name.
        store: Store to read the report from.
        plugins: Plugins to run, as comma-separated glob masks.
        perfetto: Write the Perfetto trace to PATH ('-' for standard output).
        markdown: Write the Markdown snapshot to PATH ('-' for standard output).

    Raises:
        UnknownReferenceError: The reference names no single build.
        UsageError: The build has no report, a mask is malformed, the masks select no
            export plugin, or '-' is given for more than one format.
        ReportFormatError: The stored report.json is malformed.
        PluginError: A selected plugin cannot be loaded.
        OSError: A destination cannot be written.
    """
    wanted = [
        (name, destination)
        for name, destination in (("perfetto", perfetto), ("markdown", markdown))
        if destination is not None
    ] or [("terminal", STDOUT)]
    if [destination for _, destination in wanted].count(STDOUT) > 1:
        raise UsageError("only one format can go to standard output ('-')")
    chosen = engine.select(plugins)
    if not any(isinstance(plugin, ExportHook) for plugin in chosen):
        known = ", ".join(registry.available())
        raise UsageError(f"--plugins {plugins!r} selects no export plugin; known plugins: {known}")
    report = Store(store).read_report(build)
    failed = False
    for name, destination in wanted:
        text, statuses = export_report(report, name, chosen)
        failed = failed or any(status.status != "ok" for status in statuses)
        if text is None:
            output.stderr(f"longpole: no export plugin wrote the {name} document; nothing written")
            failed = True
        else:
            _write(destination, text, name)
    return 1 if failed else 0


def _write(destination: str, text: str, what: str) -> None:
    """Put rendered text where the user asked."""
    if destination == STDOUT:
        output.stdout(text)
        return
    Path(destination).write_text(text, encoding="utf-8")
    log.info("wrote %s to %s", what, destination)
