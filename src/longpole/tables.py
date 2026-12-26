"""Plain-text tables for the listings a command prints."""

from __future__ import annotations

import io
from collections.abc import Iterable

from rich.console import Console
from rich.table import Table
from rich.text import Text

WIDTH = 100
"""Columns the output is wrapped to."""


def pairs(rows: Iterable[tuple[str, str]]) -> str:
    """Render name and value rows as two aligned columns without a header, as plain text."""
    table = Table(show_edge=False, pad_edge=False, show_header=False)
    table.add_column()
    table.add_column()
    for name, value in rows:
        table.add_row(Text(name), Text(value))  # Text: no markup, no :emoji: codes
    buffer = io.StringIO()
    Console(file=buffer, width=WIDTH, force_terminal=False, color_system=None).print(table)
    return buffer.getvalue()
