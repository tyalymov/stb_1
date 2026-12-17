"""``longpole analyze``: find what gated a run and write it to ``report.json``.

The enriched run is read from the store, the analyze plugins each write one
section, and the report is stored next to ``enriched.json`` as
``runs/<id>/report.json``, replacing an earlier one. The terminal rendering of
that report goes to standard output; ``longpole export`` renders it again later.
"""

from __future__ import annotations

from longpole import output
from longpole.commands.options import (
    DEFAULT_PLUGINS,
    DEFAULT_STORE,
    Output,
    PluginMasks,
    StorePath,
)
from longpole.errors import UsageError
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE
from longpole.report import Report, report_document
from longpole.store import Store

DEFAULT_TOP = 10


def analyze(
    run: str = "latest",
    /,
    *,
    store: StorePath = DEFAULT_STORE,
    plugins: PluginMasks = DEFAULT_PLUGINS,
    top: int = DEFAULT_TOP,
    output_format: Output = "text",
) -> int:
    """Analyze an enriched run: totals, critical path, parallelism, sizes, tests.

    Read runs/<id>/enriched.json (run longpole enrich first), let the analyze
    plugins write their sections and store the result as runs/<id>/report.json.
    Print the report: tables for a terminal, or the report document itself with
    --output-format json. One status line goes to standard error. When an
    analyze plugin fails the file is still written, without that plugin's
    section, and the exit code is 1.

    Args:
        run: Run id or prefix, latest, latest~N, label:<name>, or a run directory in the store.
        store: Store to read the run from and write the report to.
        plugins: Plugins to run, as comma-separated glob masks.
        top: Rows per table.
        output_format: text, or json for a program.

    Raises:
        UnknownReferenceError: The reference names no single run.
        UsageError: --top is less than 1, the run has not been enriched, a mask is
            malformed, the masks select no analyze plugin, or the run is a directory
            outside the store.
        EnrichedFormatError: The stored enriched.json is malformed.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        OSError: The store cannot be written.
    """
    if top < 1:
        raise UsageError("--top must be at least 1")
    where = Store(store)
    chosen = engine.select(plugins, ANALYZE)
    directory = where.resolve_run(run)
    if directory.resolve().parent != where.runs_dir.resolve():
        raise UsageError(f"run {run}: a run must be in the store {where.root}")
    enriched = where.read_enriched(directory.name)
    # The graph library is heavy and capture runs on every build; only this command pays for it.
    from longpole.analyze import analyze_run
    from longpole.export import export_report

    report = analyze_run(enriched, chosen, top=top)
    where.write_report(directory.name, report)
    drawn: str | None = None
    drawn_by: tuple[PluginStatus, ...] = ()
    if output_format == "text":
        drawn, drawn_by = export_report(report, "terminal", chosen)
    output.result(report, output_format, text=lambda _: drawn or "", data=report_document)
    bad = [status for status in (*report.plugins, *drawn_by) if status.status != "ok"]
    output.stderr(_status_line(directory.name, report, len(bad)))
    for status in bad:
        output.stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if bad else 0


def _status_line(run_id: str, report: Report, not_ok: int) -> str:
    """One line for a person: what was written and whether every plugin was fine."""
    sections = len(report.sections)
    return (
        f"longpole: report for run {run_id}: {sections} section{'s' if sections != 1 else ''}, "
        f"{not_ok} plugin{'s' if not_ok != 1 else ''} not ok"
    )
