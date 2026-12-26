"""``longpole analyze``: find what gated a build, straight from the store.

The build is read with the operations that belong with it, the core and the
selected plugins build the execution graph, the core analyses it and writes
the sections, all in memory, and the report is stored under the build's
configure key as ``reports/<build>/report.json``, replacing an earlier one. A
store without a build still gets a report, in ``reports/no-build/``, that says
so. Standard error gets one status line; ``--output-format json`` prints the
report document on standard output.
"""

from __future__ import annotations

from pathlib import Path

from longpole import output, records
from longpole.analyze import analyze_run
from longpole.commands.options import (
    DEFAULT_PLUGIN_MASKS,
    DEFAULT_STORE,
    Output,
    PluginMasks,
    StorePath,
)
from longpole.errors import UsageError
from longpole.plugins import engine
from longpole.plugins.api import EnrichHook
from longpole.report import Report, report_document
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
    the test run and install that followed it, analyze them with the selected
    plugins and store the report as <key>/reports/<build>/report.json. Print
    one status line to standard error, and the report document itself with
    --output-format json. When a plugin fails the report
    is still written, as if the plugin was not selected, and the exit code is 1. A
    store without a build gives a report that says so, and exit code 0.

    Args:
        store: Store to read the build from and write the report to.
        build: Build to analyze: latest, latest~N, label:<name> or a prefix of its name.
        repo_root: Directory that source paths are relative to; must contain the
            source directory CMake reported (default: that source directory).
        plugins: Plugins to run besides the core, as comma-separated glob masks.
        top: Rows per table.
        output_format: text for the status line only, or json for the report document.

    Raises:
        UsageError: --top is less than 1, a mask is malformed or names the core, or
            the repo root does not contain the source directory.
        UnknownReferenceError: ``--build`` names no single build.
        PluginError: A selected plugin cannot be loaded; nothing is written.
        SnippetFormatError: A snippet of the build's operations cannot be read;
            nothing is written.
        StoreFormatError: A manifest of the build's operations is malformed.
        OSError: The store cannot be written.
    """
    if top < 1:
        raise UsageError("--top must be at least 1")
    enrichers = [p for p in engine.select(plugins) if isinstance(p, EnrichHook)]
    where = Store(store)
    found = where.find_build(build)
    run = records.load(where, found, repo_root=repo_root)
    report = analyze_run(run, enrichers, top=top).report
    path = where.write_report(found, report)
    output.result(report, output_format, text=lambda _: "", data=report_document)
    bad = [status for status in report.plugins if status.status != "ok"]
    output.stderr(_status_line(path, report, len(bad)))
    for status in bad:
        output.stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if bad else 0


def _status_line(path: Path, report: Report, not_ok: int) -> str:
    """One line for a person: what was written and whether every plugin was fine."""
    sections = len(report.sections)
    return (
        f"longpole: wrote {path}: {sections} section{'s' if sections != 1 else ''}, "
        f"{not_ok} plugin{'s' if not_ok != 1 else ''} not ok"
    )
