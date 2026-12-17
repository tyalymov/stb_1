"""Markdown pieces the export plugins share: tables and collapsible blocks.

Kept out of the plugins so that a plugin can draw a table without importing
another plugin. It needs only the standard library.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def folded(title: str, body: list[str]) -> list[str]:
    """A table inside a collapsible block."""
    return [f"<details><summary>{title}</summary>", "", *body, "", "</details>", ""]


_CELL_LIMIT = 200
"""Longest cell, in characters, before it is cut with an ellipsis."""


def table(columns: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    """A GitHub-flavoured Markdown table.

    A cell stays on one line, so a command line with newlines cannot end the row.
    """
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for row in rows:
        lines.append("| " + " | ".join(_cell(cell) for cell in row) + " |")
    return lines


def _cell(text: str) -> str:
    """One cell: whitespace collapsed to single spaces, cut when long, pipes and backticks safe.

    A cell that is a code span (starts and ends with a backtick) keeps its two
    backticks; the ones inside become apostrophes, as a span cannot hold them.
    """
    text = " ".join(text.split())
    code = len(text) > 1 and text.startswith("`") and text.endswith("`")
    body = text[1:-1] if code else text
    if len(body) > _CELL_LIMIT:
        body = body[: _CELL_LIMIT - 1] + "\u2026"
    body = body.replace("|", "\\|")
    body = body.replace("`", "'") if code else body.replace("`", "\\`")
    return f"`{body}`" if code else body
