"""Choosing plugins by glob masks, the way clang-tidy chooses checks.

``--plugins "acme.*,-acme.slow,clang"`` is a comma-separated list read left
to right. A plain mask adds every plugin id it matches, a mask with a
leading ``-`` removes the ones it matches from what was added so far. An
empty value chooses nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase

from longpole.errors import UsageError


def parse_masks(text: str) -> tuple[str, ...]:
    """Split a ``--plugins`` value into masks; an empty value is no masks.

    Raises:
        UsageError: An item is empty (``a,,b``, a trailing comma, or just ``-``),
            or contains a quote or whitespace.
    """
    if text == "":
        return ()
    masks = tuple(item.strip() for item in text.split(","))
    for mask in masks:
        if mask in ("", "-"):
            raise UsageError(f"--plugins {text!r}: empty mask")
        if '"' in mask or any(character.isspace() for character in mask):
            raise UsageError(f"--plugins {text!r}: mask {mask!r} has a quote or a space")
    return masks


def select(masks: Iterable[str], ids: Iterable[str]) -> tuple[str, ...]:
    """The ids the masks choose, sorted.

    A mask that matches nothing is not an error here; the caller decides
    whether that deserves a word.
    """
    chosen: set[str] = set()
    known = tuple(ids)
    for mask in masks:
        if mask.startswith("-"):
            chosen -= {plugin for plugin in known if fnmatchcase(plugin, mask[1:])}
        else:
            chosen |= {plugin for plugin in known if fnmatchcase(plugin, mask)}
    return tuple(sorted(chosen))
