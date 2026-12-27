"""The one place that writes to standard output.

Standard output carries results: tables, JSON, paths. Tests and pipes parse
it, so nothing else may end up there. Messages go through :mod:`logging`,
which ``longpole.cli`` configures.

The stream is looked up when a function is called, not at import time, so output
lands in whatever ``sys.stdout`` is at that moment; pytest's ``capsys`` swaps it
per test.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from typing import Literal

from longpole.database import Result, Value
from longpole.errors import QueryError

RowsFormat = Literal["table", "json", "csv"]
"""How :func:`rows` prints a query: aligned columns, objects by column name, or CSV."""


def rows(found: Result, output_format: RowsFormat) -> None:
    """Print the rows of a query, a header first, with every value whole.

    The table pads each column to its widest value and never wraps or cuts
    one, so a pipe gets what the database holds. NULL is an empty cell in the
    table and in CSV, and ``null`` in JSON. A blob is written as lowercase hex
    in every format, since none of them can hold bytes.
    """
    if output_format == "json":
        if len(set(found.columns)) < len(found.columns):
            raise QueryError(
                "JSON output needs distinct column names; give the columns distinct aliases with AS"
            )
        objects = [
            {column: _plain(value) for column, value in zip(found.columns, row, strict=True)}
            for row in found.rows
        ]
        try:
            text = json.dumps(objects, indent=2, allow_nan=False)
        except ValueError as exc:
            raise QueryError(
                "JSON output cannot hold an infinite number; use --output-format table or csv"
            ) from exc
        stdout(text)
        return
    lines = [found.columns, *(tuple(_cell(value) for value in row) for row in found.rows)]
    if output_format == "csv":
        for line in lines:
            record = io.StringIO()
            # csv quotes "\r" only when the line terminator holds it, so end with "\n" afterwards.
            csv.writer(record, lineterminator="\r\n").writerow(line)
            sys.stdout.write(record.getvalue().removesuffix("\r\n") + "\n")
        return
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    for line in lines:
        cells = list(line)
        while cells and not cells[-1]:
            cells.pop()
        padded = [cell.ljust(width) for cell, width in zip(cells[:-1], widths, strict=False)]
        sys.stdout.write("  ".join([*padded, *cells[-1:]]) + "\n")


def _plain(value: Value) -> object:
    """A value as JSON can hold it: a blob as hex, anything else unchanged."""
    return value.hex() if isinstance(value, bytes) else value


def _cell(value: Value) -> str:
    """A value as text: NULL as nothing, a blob as hex."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def stdout(text: str) -> None:
    """Write a result to standard output, ending it with a newline if it lacks one."""
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
