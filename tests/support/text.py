"""Text compared without its layout, which tools pick by terminal width and path length."""

from __future__ import annotations


def normalize(text: str) -> str:
    return " ".join(text.split())
