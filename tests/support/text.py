"""Text compared without its layout: line breaks, indentation, runs of spaces."""

from __future__ import annotations


def normalize(text: str) -> str:
    """Trim the text and make each run of whitespace one space.

    Tools wrap and indent their output by terminal width and path length,
    which a test does not pin. The words and their order stay.
    """
    return " ".join(text.split())
