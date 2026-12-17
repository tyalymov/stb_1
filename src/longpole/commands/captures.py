"""``longpole captures``: what the store holds.

Without an action the command lists the captures in the store, newest last so
the latest is where the eye lands at the bottom of a terminal. ``show``
prints one capture's manifest, ``prune`` deletes old captures by count or by age.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from cyclopts import App

from longpole import dump, output
from longpole.commands.options import DEFAULT_STORE, Age, Output, StorePath
from longpole.errors import UsageError
from longpole.model import DataVersion, Manifest
from longpole.output import OutputFormat
from longpole.store import CaptureSummary, Store
from longpole.tables import render, table

log = logging.getLogger(__name__)

app = App(
    name="captures",
    help="List captures; 'captures show' prints one, 'captures prune' deletes old ones.",
)


@app.default
def list_runs(
    *,
    store: StorePath = DEFAULT_STORE,
    since: Age = None,
    label: str | None = None,
    output_format: Output = "text",
) -> int:
    """List the captures in the store, newest last.

    Args:
        store: Store to list.
        since: Only captures captured within AGE, e.g. 90m, 12h or 7d.
        label: Only captures carrying this label.
        output_format: text, or json for a program.
    """
    return _list(Store(store), since=since, label=label, output_format=output_format)


@app.command
def show(
    capture: str = "latest", /, *, store: StorePath = DEFAULT_STORE, output_format: Output = "text"
) -> int:
    """Print one capture's manifest.

    Args:
        capture: Capture id or prefix, latest, latest~N, label:<name>,
            or a dump path.
        store: Store to read.
        output_format: text, or json for a program.

    Raises:
        UnknownReferenceError: The reference names no capture.
        DumpFormatError: The capture on disk is malformed.
    """
    return _show(Store(store), capture, output_format=output_format)


@app.command
def prune(
    *,
    store: StorePath = DEFAULT_STORE,
    keep: int | None = None,
    older_than: Age = None,
    output_format: Output = "text",
) -> int:
    """Delete old captures by count or by age.

    Args:
        store: Store to prune.
        keep: Keep only the N newest captures.
        older_than: Delete captures older than AGE, e.g. 90d.
        output_format: text, or json for a program.

    Raises:
        UsageError: Neither limit was given, or --keep is negative.
    """
    if keep is None and older_than is None:
        raise UsageError("captures prune: give --keep N, --older-than AGE, or both")
    if keep is not None and keep < 0:
        raise UsageError("captures prune: --keep must not be negative")
    return _prune(Store(store), keep=keep, older_than=older_than, output_format=output_format)


def _list(
    store: Store,
    *,
    since: timedelta | None,
    label: str | None,
    output_format: OutputFormat,
) -> int:
    """Print the catalogue."""
    cutoff = datetime.now(UTC) - since if since is not None else None
    summaries = store.list(label=label, since=cutoff)

    def text(found: list[CaptureSummary]) -> str:
        if not found:
            return f"no captures in {store.root}"
        trees = {summary.build_dir for summary in found}
        return _catalogue(found, len(trees) == 1)

    output.result(summaries, output_format, text=text)
    return 0


def _catalogue(summaries: list[CaptureSummary], one_tree: bool) -> str:
    """The listing as aligned lines.

    A table with six columns does not fit a terminal without truncating
    ids or paths, so each capture is one line of fixed-width fields, and the
    build directory, when the listing spans several trees, follows on an
    indented line of its own where it can be as long as it needs to be.
    Durations are not listed: the summary knows only what the callback knew,
    and it did not parse the snippets.
    """
    hook_width = max(len(summary.hook) for summary in summaries)
    lines: list[str] = []
    for summary in summaries:
        fields = [
            summary.capture_id,
            summary.created_at.strftime("%Y-%m-%d %H:%M"),
            summary.hook.ljust(hook_width),
            f"{summary.step_count:>5} steps",
        ]
        if summary.labels:
            fields.append(", ".join(summary.labels))
        lines.append("  ".join(fields))
        if not one_tree:
            lines.append(f"    {summary.build_dir}")
    return "\n".join(lines)


def _show(store: Store, ref: str, *, output_format: OutputFormat) -> int:
    """Print one capture's manifest.

    Raises:
        UnknownReferenceError: The reference names no capture.
        DumpFormatError: The capture on disk is malformed.
    """
    directory = store.resolve(ref)
    manifest = dump.read_manifest(directory)
    summary = CaptureSummary.read(directory)
    # Only a configure copies the File API reply into its dump.
    has_graph = dump.reply_dir(directory).is_dir()
    # A capture whose index cannot be read still shows its manifest.
    version = None if summary.problem else dump.read_index(directory).version
    found = (summary, manifest, version, has_graph)
    output.result(
        found,
        output_format,
        text=lambda f: _manifest_table(*f),
        data=lambda f: _manifest_document(*f),
    )
    return 0


def _manifest_document(
    summary: CaptureSummary, manifest: Manifest, version: DataVersion | None, has_graph: bool
) -> dict[str, object]:
    """The capture id, the manifest and two counts, for JSON."""
    document: dict[str, object] = {"capture_id": summary.capture_id, **asdict(manifest)}
    document["data_version"] = asdict(version) if version is not None else None
    document["steps"] = summary.step_count
    document["has_graph"] = has_graph
    return document


def _manifest_table(
    summary: CaptureSummary, manifest: Manifest, version: DataVersion | None, has_graph: bool
) -> str:
    """The manifest as a key/value table."""
    environment = manifest.environment
    rows = [
        ("capture", summary.capture_id),
        ("captured", summary.created_at.isoformat()),
        ("hook", manifest.hook),
        ("build dir", manifest.build_dir),
        ("data version", str(version) if version is not None else ""),
        ("cmake", environment.cmake_version or ""),
        ("generator", environment.generator or ""),
        ("cores", str(environment.cpu_count) if environment.cpu_count is not None else ""),
        ("labels", ", ".join(manifest.labels)),
        ("steps", str(summary.step_count)),
        ("graph", "yes" if has_graph else "no"),
        ("longpole", manifest.tool_version),
    ]
    return render(table(None, ("", ""), rows, show_header=False))


def _prune(
    store: Store, *, keep: int | None, older_than: timedelta | None, output_format: OutputFormat
) -> int:
    """Delete captures and say which."""
    deleted = store.prune(keep=keep, older_than=older_than)
    output.result(deleted, output_format, text="\n".join)
    log.info("deleted %d capture(s) from %s", len(deleted), store.root)
    return 0
