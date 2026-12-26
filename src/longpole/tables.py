"""Plain-text tables for the listings a command prints."""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence

from rich.console import Console, Group, RenderableType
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
    title: str | None,
    columns: Sequence[str],
    rows: Iterable[Sequence[str]],
    *,
    right_aligned: Iterable[int] = (),
    show_header: bool = True,
) -> RenderableType:
    """Build a table, optionally captioned.

    The caption is a line of its own above the table rather than rich's
    table title, which wraps to the table's width and breaks long paths
    across lines.
    """
    aligned = set(right_aligned)
    built = Table(show_edge=False, pad_edge=False, show_header=show_header)
    for index, column in enumerate(columns):
        built.add_column(column, justify="right" if index in aligned else "left", no_wrap=False)
    for row in rows:
        built.add_row(*(Text(cell) for cell in row))  # Text: no markup, no :emoji: codes
    if title is None:
        return built
    return Group(Text(title), built)
