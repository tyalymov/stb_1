"""``longpole analyze``: find what gated a build, straight from the store.

The build is read with the operations that belong with it, the plugins build
the execution graph and write their sections, all in memory, and the report is
stored under the build's configure key as ``reports/<build>/report.json``,
replacing an earlier one. A store without a build still gets a report, in
``reports/no-build/``, that says so, so ``analyze`` then ``export`` works in a
CI job that recorded nothing. The terminal rendering of the report goes to
standard output; ``longpole export`` renders it again later.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from longpole import __version__, output
from longpole.assemble import Selection, assemble_run, select_pass
from longpole.commands.options import (
    DEFAULT_PLUGIN_MASKS,
    DEFAULT_STORE,
    Output,
    PluginMasks,
    StorePath,
)
from longpole.errors import UsageError
from longpole.model import BuildHeader, PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, ASSEMBLE, ENRICH
from longpole.report import Report, report_document
from longpole.run import Run
from longpole.store import Store

DEFAULT_TOP = 10


def analyze(
    *,
    store: StorePath = DEFAULT_STORE,
    build: str = "latest",
    repo_root: Path | None = None,
    plugins: PluginMasks = DEFAULT_PLUGIN_MASKS,
    top: int = DEFAULT_TOP,
    output_format: Output = "text",
) -> int:
    """Analyze a build: totals, critical path, parallelism, sizes, tests.

    Take the newest build in the store, the configure of its configure key and
    the test run and install that followed it, let the plugins read them and
    store the report as <key>/reports/<build>/report.json. Print the report:
    tables for a terminal, or the report document itself with --output-format
    json. One status line goes to standard error. When a plugin fails the report
    is still written, without that plugin's part, and the exit code is 1. A
    store without a build gives a report that says so, and exit code 0.

    Args:
        store: Store to read the build from and write the report to.
        build: Build to analyze: latest, latest~N, label:<name> or a prefix of its name.
        repo_root: Directory that source paths are relative to; must contain the
            source directory CMake reported (default: that source directory).
        plugins: Plugins to run, as comma-separated glob masks.
        top: Rows per table.
        output_format: text, or json for a program.

    Raises:
        UsageError: --top is less than 1, a mask is malformed, the masks select no
            plugin of analyze, or the repo root does not contain the source directory.
        UnknownReferenceError: ``--build`` names no single build.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        StoreFormatError: A manifest of the build's operations is malformed.
        OSError: The store cannot be written.
    """
    if top < 1:
        raise UsageError("--top must be at least 1")
    chosen = engine.select(plugins, ASSEMBLE, ENRICH, ANALYZE)
    where = Store(store)
    selection = select_pass(where, build)
    run = assemble_run(where, selection, chosen, repo_root=repo_root, now=datetime.now(UTC))
    # The graph library is heavy and capture runs on every build; only this command pays for it.
    from longpole.analyze import analyze_run
    from longpole.enrich import enrich_run
    from longpole.export import export_report

    enriched = enrich_run(run, chosen, store_root=where.root)
    report = analyze_run(enriched, chosen, top=top, header=_header(selection, run))
    path = where.write_report(selection.build, report)
    drawn: str | None = None
    drawn_by: tuple[PluginStatus, ...] = ()
    if output_format == "text":
        drawn, drawn_by = export_report(report, "terminal", chosen)
    output.result(report, output_format, text=lambda _: drawn or "", data=report_document)
    bad = [status for status in (*report.plugins, *drawn_by) if status.status != "ok"]
    output.stderr(_status_line(path, report, len(bad)))
    for status in bad:
        output.stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if bad else 0


def _header(selection: Selection, run: Run) -> BuildHeader:
    """The header of the report: the build of the pass, with the run's roots and labels."""
    build = selection.build
    return BuildHeader(
        build=build.name if build is not None else None,
        key=build.key if build is not None else None,
        tree=selection.tree,
        source_dir=run.run.source_dir,
        source_root=run.run.source_root,
        labels=run.run.labels,
        tool_version=__version__,
    )


def _status_line(path: Path, report: Report, not_ok: int) -> str:
    """One line for a person: what was written and whether every plugin was fine."""
    sections = len(report.sections)
    return (
        f"longpole: wrote {path}: {sections} section{'s' if sections != 1 else ''}, "
        f"{not_ok} plugin{'s' if not_ok != 1 else ''} not ok"
    )
