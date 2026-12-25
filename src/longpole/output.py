"""The one place that writes to standard output and standard error.

Standard output carries results: tables, JSON, paths. Tests and pipes parse
it, so nothing else may end up there. Standard error carries messages for a
person: the one-line status of a callback. Log records also go to standard
error, through :mod:`logging`, which ``longpole.cli`` configures.

A command hands its result to :func:`result` together with the
``--output-format`` the user chose; the choice of representation is made
here, once, and a new format is one more branch in this file. The rows of a
query go to :func:`rows`, which has a format of its own for spreadsheets.

Everything looks up the stream when called rather than at import time, so
output lands in whatever ``sys.stdout`` and ``sys.stderr`` are at that
moment; pytest's ``capsys`` swaps them per test.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, TypeVar

from longpole.database import Result, Value

OutputFormat = Literal["text", "json"]
"""What a command prints: ``text`` for people, ``json`` for other programs."""

RowsFormat = Literal["table", "json", "csv"]
"""How :func:`rows` prints a query: aligned columns, objects by column name, or CSV."""

T = TypeVar("T")


def result(
    value: T,
    output_format: OutputFormat,
    *,
    text: Callable[[T], str],
    data: Callable[[T], object] | None = None,
) -> None:
    """Print a command's result in the format the user asked for."""
    if output_format == "json":
        document = value if data is None else data(value)
        stdout(json.dumps(document, indent=2, default=_encode))
    else:
        rendered = text(value)
        if rendered:
            stdout(rendered)


def rows(found: Result, output_format: RowsFormat) -> None:
    """Print the rows of a query, a header first, with every value whole.

    The table pads each column to its widest value and never wraps or cuts
    one, so a pipe gets what the database holds. NULL is an empty cell in the
    table and in CSV, and ``null`` in JSON. A blob is written as lowercase hex
    in every format, since none of them can hold bytes.
    """
    if output_format == "json":
        objects = [
            {column: _plain(value) for column, value in zip(found.columns, row, strict=True)}
            for row in found.rows
        ]
        stdout(json.dumps(objects, indent=2))
        return
    lines = [found.columns, *(tuple(_cell(value) for value in row) for row in found.rows)]
    if output_format == "csv":
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="\n").writerows(lines)
        stdout(buffer.getvalue())
        return
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    stdout(
        "\n".join(
            "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
            for line in lines
        )
    )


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


def _encode(value: object) -> object:
    """Tell ``json.dumps`` how to write the types our results contain.

    Raises:
        TypeError: Anything else; the result is not meant for JSON.
    """
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serialisable")


def stdout(text: str) -> None:
    """Write a result to standard output, ending it with a newline if it lacks one."""
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def stderr(text: str) -> None:
    """Write a message for a person to standard error, ending it with a newline if it lacks one."""
    sys.stderr.write(text if text.endswith("\n") else text + "\n")
