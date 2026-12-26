"""Plain-text tables for the listings a command prints."""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence

from rich.console import Console, RenderableType
from rich.table import Table
from rich.text import Text

WIDTH = 100
"""Columns the output is wrapped to."""


def render(*renderables: RenderableType) -> str:
    """Render ``rich`` objects to plain text."""
    buffer = io.StringIO()
    console = Console(file=buffer, width=WIDTH, force_terminal=False, color_system=None)
    for renderable in renderables:
        console.print(renderable)
    return buffer.getvalue()


def table(
    columns: Sequence[str], rows: Iterable[Sequence[str]], *, show_header: bool = True
) -> RenderableType:
    """Build a table of left-aligned text cells."""
    built = Table(show_edge=False, pad_edge=False, show_header=show_header)
    for column in columns:
        built.add_column(column, no_wrap=False)
    for row in rows:
        built.add_row(*(Text(cell) for cell in row))  # Text: no markup, no :emoji: codes
    return built
