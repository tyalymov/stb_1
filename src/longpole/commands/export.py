"""``longpole export``: write a capture out in a format another tool reads.

The report lives in the store as data; this command renders it. Each
format is a flag with a destination path, so one invocation can write
several files. A destination of ``-`` sends that format to standard output
instead, which only makes sense for one format at a time.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import output
from longpole.analyzers.report import build_report
from longpole.commands.options import DEFAULT_STORE, StorePath
from longpole.errors import UnknownReferenceError, UsageError
from longpole.exporters import markdown as markdown_snapshot
from longpole.exporters import perfetto as perfetto_trace
from longpole.model import Capture
from longpole.store import Store

log = logging.getLogger(__name__)

STDOUT = "-"


def export(
    capture: str | None = None,
    /,
    *,
    store: StorePath = DEFAULT_STORE,
    perfetto: Annotated[str | None, Parameter(metavar="PATH", allow_leading_hyphen=True)] = None,
    markdown: Annotated[str | None, Parameter(metavar="PATH", allow_leading_hyphen=True)] = None,
) -> int:
    """Write a capture as a Perfetto trace or a Markdown snapshot.

    Render one stored capture for another tool. --perfetto writes a Chrome JSON
    trace that ui.perfetto.dev opens directly; --markdown writes a snapshot
    for a CI job summary or check capture. Defaults to the newest capture in the
    store.

    Args:
        capture: Capture id or prefix, latest, latest~N, label:<name>,
            or a dump path.
        store: Store to read.
        perfetto: Write the Perfetto trace to PATH ('-' for standard output).
        markdown: Write the Markdown snapshot to PATH ('-' for standard output).

    Raises:
        UsageError: No format was requested.
        UnknownReferenceError: The reference names no capture, or there is no capture to default to.
        DumpFormatError: The stored capture is malformed.
        OSError: A destination cannot be written.
    """
    if perfetto is None and markdown is None:
        raise UsageError(
            "export: choose at least one format, e.g. --perfetto trace.json or --markdown run.md"
        )
    loaded = load_capture(Store(store), capture)
    report = build_report(loaded)
    if perfetto is not None:
        _write(perfetto, perfetto_trace.format_trace(loaded, report), "Perfetto trace")
    if markdown is not None:
        _write(markdown, markdown_snapshot.format_markdown(report), "Markdown snapshot")
    return 0


def _write(destination: str, text: str, what: str) -> None:
    """Put rendered text where the user asked."""
    if destination == STDOUT:
        output.stdout(text)
        return
    Path(destination).write_text(text, encoding="utf-8")
    log.info("wrote %s to %s", what, destination)


def load_capture(store: Store, ref: str | None) -> Capture:
    """Pick the capture to export.

    Raises:
        UnknownReferenceError: The reference matches nothing, or the store is empty.
        DumpFormatError: The capture on disk is malformed.
    """
    if ref is not None:
        return store.read(ref)
    latest = store.latest()
    if latest is None:
        raise UnknownReferenceError(
            f"no captures in {store.root}; "
            "build with instrumentation enabled first (longpole enable)"
        )
    return latest
