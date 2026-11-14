"""``longpole analyze``: the report of one stored capture.

Without a capture reference the command picks the newest capture in the store. A
reference selects any other capture: an id or prefix, ``latest``, ``latest~N``,
``label:<name>`` or the path of a dump.
"""

from __future__ import annotations

from longpole import output
from longpole.analyzers.report import build_report, to_json
from longpole.commands.options import DEFAULT_STORE, Output, StorePath
from longpole.errors import UnknownReferenceError
from longpole.exporters import terminal
from longpole.model import Capture
from longpole.store import Store

DEFAULT_TOP = 10


def analyze(
    capture: str | None = None,
    /,
    *,
    store: StorePath = DEFAULT_STORE,
    top: int = DEFAULT_TOP,
    output_format: Output = "text",
) -> int:
    """Report on a capture: totals, phases, slowest items, critical path, parallelism, sizes.

    Print the report of one stored capture: totals and phases, the slowest
    targets, sources, custom commands and tests, the critical path, the
    parallelism over time and the artifact sizes. Defaults to the newest capture
    in the store.

    Args:
        capture: Capture id or prefix, latest, latest~N, label:<name>,
            or a dump path.
        store: Store to read.
        top: Rows per table.
        output_format: text, or json for a program.

    Raises:
        UnknownReferenceError: The reference names no capture, or there is no capture to default to.
        DumpFormatError: The stored capture is malformed.
    """
    report = build_report(load_capture(Store(store), capture), top=top)
    output.result(report, output_format, text=terminal.format_report, data=to_json)
    return 0


def load_capture(store: Store, ref: str | None) -> Capture:
    """Pick the capture to analyse.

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
