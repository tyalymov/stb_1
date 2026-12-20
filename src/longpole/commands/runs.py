"""``longpole runs``: the assembled runs the store holds.

Without an action the command lists the runs, newest last. ``show`` prints one
run's header, counts, stages and warnings, ``prune`` deletes old runs by count
or by age. Captures are never touched.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from cyclopts import App

from longpole import output
from longpole.commands.options import DEFAULT_STORE, Age, Output, StorePath
from longpole.enriched import read_enriched
from longpole.errors import UsageError
from longpole.output import OutputFormat
from longpole.run import Run, read_run
from longpole.store import RunSummary, Store
from longpole.tables import render, table

log = logging.getLogger(__name__)

app = App(
    name="runs",
    help="List runs; 'runs show' prints one, 'runs prune' deletes old ones.",
)


@app.default
def list_runs(
    *,
    store: StorePath = DEFAULT_STORE,
    since: Age = None,
    label: str | None = None,
    output_format: Output = "text",
) -> int:
    """List the runs in the store, newest last.

    Args:
        store: Store to list.
        since: Only runs assembled within AGE, e.g. 90m, 12h or 7d.
        label: Only runs carrying this label.
        output_format: text, or json for a program.
    """
    return _list(Store(store), since=since, label=label, output_format=output_format)


@app.command
def show(
    run: str = "latest", /, *, store: StorePath = DEFAULT_STORE, output_format: Output = "text"
) -> int:
    """Print one run's header, counts, stages and warnings.

    Args:
        run: Run id or prefix, latest, latest~N, label:<name>, or a run directory in the store.
        store: Store to read.
        output_format: text, or json for a program.

    Raises:
        UnknownReferenceError: The reference names no run.
        UsageError: The run is a directory outside the store.
        RunFormatError: The run on disk is malformed.
        EnrichedFormatError: The run's enriched.json is malformed.
    """
    return _show(Store(store), run, output_format=output_format)


@app.command
def prune(
    *,
    store: StorePath = DEFAULT_STORE,
    keep: int | None = None,
    older_than: Age = None,
    output_format: Output = "text",
) -> int:
    """Delete old runs by count or by age; what CMake recorded stays.

    Args:
        store: Store to prune.
        keep: Keep only the N newest runs.
        older_than: Delete runs older than AGE, e.g. 90d.
        output_format: text, or json for a program.

    Raises:
        UsageError: Neither limit was given, or --keep is negative.
    """
    if keep is None and older_than is None:
        raise UsageError("runs prune: give --keep N, --older-than AGE, or both")
    if keep is not None and keep < 0:
        raise UsageError("runs prune: --keep must not be negative")
    deleted = Store(store).prune_runs(keep=keep, older_than=older_than)
    output.result(deleted, output_format, text="\n".join)
    log.info("deleted %d run(s) from %s", len(deleted), store)
    return 0


def _list(
    store: Store, *, since: timedelta | None, label: str | None, output_format: OutputFormat
) -> int:
    """Print the catalogue."""
    cutoff = datetime.now(UTC) - since if since is not None else None
    found = [
        summary
        for summary in store.run_summaries()
        if (label is None or label in summary.labels)
        and (cutoff is None or summary.created_at >= cutoff)
    ]

    def text(summaries: list[RunSummary]) -> str:
        if not summaries:
            return f"no runs in {store.root}"
        trees = {summary.build_dir for summary in summaries}
        return _catalogue(summaries, len(trees) == 1)

    output.result(found, output_format, text=text)
    return 0


def _catalogue(summaries: list[RunSummary], one_tree: bool) -> str:
    """The listing as one line per run; the build directory, when trees differ, on its own line."""
    lines: list[str] = []
    for summary in summaries:
        fields = [
            summary.run_id,
            summary.created_at.strftime("%Y-%m-%d %H:%M"),
            summary.stages[-1].ljust(len("assemble")),
        ]
        if summary.labels:
            fields.append(", ".join(summary.labels))
        if summary.problem:
            fields.append(f"(problem: {summary.problem})")
        lines.append("  ".join(fields))
        if not one_tree:
            lines.append(f"    {summary.build_dir or '(no build tree)'}")
    return "\n".join(lines)


def _show(store: Store, ref: str, *, output_format: OutputFormat) -> int:
    """Print one run.

    Raises:
        UnknownReferenceError: The reference names no run.
        UsageError: The run is a directory outside the store.
        RunFormatError: The run on disk is malformed.
        EnrichedFormatError: The run's enriched.json is malformed.
    """
    directory = store.resolve_stored_run(ref)
    loaded = read_run(directory)
    summary = RunSummary(
        run_id=directory.name,
        labels=loaded.run.labels,
        build_dir=loaded.run.build_dir,
        stages=store.run_stages(directory),
    )
    warnings = _warnings(directory.name, loaded, store, summary.stages)
    output.result(
        (loaded, summary, warnings),
        output_format,
        text=lambda found: _run_table(*found),
        data=lambda found: _run_document(*found),
    )
    return 0


def _warnings(
    run_id: str, loaded: Run, store: Store, stages: tuple[str, ...]
) -> dict[str, tuple[str, ...]]:
    """What assemble and enrich noticed, by stage name; stages with nothing to say are left out."""
    found = {"assemble": loaded.warnings}
    if "enrich" in stages:
        found["enrich"] = read_enriched(store.runs_dir / run_id).warnings
    return {stage: texts for stage, texts in found.items() if texts}


def _run_document(
    loaded: Run, summary: RunSummary, warnings: dict[str, tuple[str, ...]]
) -> dict[str, object]:
    """The run header, counts, stages and warnings, for JSON."""
    return {
        "run_id": summary.run_id,
        **asdict(loaded.run),
        "stages": summary.stages,
        "commands": len(loaded.commands),
        "targets": len(loaded.targets.nodes),
        "tests": len(loaded.tests),
        "warnings": warnings,
    }


def _run_table(loaded: Run, summary: RunSummary, warnings: dict[str, tuple[str, ...]]) -> str:
    """The run as a key/value table, warnings after it."""
    header = loaded.run
    rows = [
        ("run", summary.run_id),
        ("assembled", summary.created_at.isoformat()),
        ("build dir", header.build_dir or ""),
        ("source dir", header.source_dir or ""),
        ("labels", ", ".join(header.labels)),
        ("stages", ", ".join(summary.stages)),
        ("commands", str(len(loaded.commands))),
        ("targets", str(len(loaded.targets.nodes))),
        ("tests", str(len(loaded.tests))),
        ("longpole", header.tool_version),
    ]
    parts = [render(table(None, ("", ""), rows, show_header=False))]
    parts += [f"{stage} warning: {text}" for stage, texts in warnings.items() for text in texts]
    return "\n".join(parts)
