"""``longpole analyze``: find what gated a build, straight from the store.

The build is read with the operations that belong with it, the core builds
the execution graph, analyses it and writes the sections, all in memory, and
the report is stored under the build's configure key as
``reports/<build>/report.json``, replacing an earlier one. A store without a
build still gets a report, in ``reports/no-build/``, that says so. Standard
error gets one status line; ``--output-format json`` prints the report
document on standard output.
"""

from __future__ import annotations

from pathlib import Path

from longpole import output, records
from longpole.analyze import analyze_run
from longpole.commands.options import DEFAULT_STORE, Output, StorePath
from longpole.errors import UsageError
from longpole.report import report_document
from longpole.store import Store

DEFAULT_TOP = 10


def analyze(
    *,
    store: StorePath = DEFAULT_STORE,
    build: str = "latest",
    repo_root: Path | None = None,
    top: int = DEFAULT_TOP,
    output_format: Output = "text",
) -> int:
    """Analyze a build: totals, critical path, parallelism, sizes, tests.

    Take the newest build in the store, the configure of its configure key and
    the test run and install that followed it, analyze them and store the
    report as <key>/reports/<build>/report.json. Print one status line to
    standard error, and the report document itself with --output-format json.
    A store without a build gives a report that says so. Plugins run only in
    longpole report.

    Args:
        store: Store to read the build from and write the report to.
        build: Build to analyze: latest, latest~N, label:<name> or a prefix of its name.
        repo_root: Directory that source paths are relative to; must contain the
            source directory CMake reported (default: that source directory).
        top: Rows per table.
        output_format: text for the status line only, or json for the report document.

    Raises:
        UsageError: --top is less than 1, or the repo root does not contain the
            source directory.
        UnknownReferenceError: ``--build`` names no single build.
        SnippetFormatError: A snippet of the build's operations cannot be read;
            nothing is written.
        StoreFormatError: A manifest of the build's operations is malformed.
        OSError: The store cannot be written.
    """
    if top < 1:
        raise UsageError("--top must be at least 1")
    where = Store(store)
    found = where.find_build(build)
    run = records.load(where, found, repo_root=repo_root)
    report = analyze_run(run, top=top).report
    path = where.write_report(found, report)
    output.result(report, output_format, text=lambda _: "", data=report_document)
    sections = len(report.sections)
    output.stderr(f"longpole: wrote {path}: {sections} section{'s' if sections != 1 else ''}")
    return 0
