"""Plugin masks: comma-separated globs, left to right, a leading minus removes."""

from __future__ import annotations

import pytest

from longpole.errors import UsageError
from longpole.plugins.masks import parse_masks, select

IDS = ["core.actions", "core.ctest", "clang", "clang.timing"]


def test_masks_are_split_on_commas_and_trimmed() -> None:
    """Spaces around a comma are harmless; the masks come out in order."""
    assert parse_masks("core.*, -core.ctest ,clang") == ("core.*", "-core.ctest", "clang")


@pytest.mark.parametrize("text", ["", ",", "a,,b", "a,", "-", "a,-", 'a"b', "a b"])
def test_bad_masks_are_usage_errors(text: str) -> None:
    """An empty item, a bare minus, a quote or a space inside a mask is refused."""
    with pytest.raises(UsageError, match="--plugins"):
        parse_masks(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("core.*", ["core.actions", "core.ctest"]),
        ("*", sorted(IDS)),
        ("core.*,-core.ctest", ["core.actions"]),
        ("-core.ctest,core.*", ["core.actions", "core.ctest"]),
        ("core.*,clang", ["clang", "core.actions", "core.ctest"]),
        ("clang*,-*.timing", ["clang"]),
        ("core.act?ons", ["core.actions"]),
        ("nothing", []),
        ("CORE.*", []),
    ],
)
def test_select_applies_masks_left_to_right(text: str, expected: list[str]) -> None:
    """Plain masks add, minus masks remove from what is chosen so far; case counts."""
    assert select(parse_masks(text), IDS) == tuple(expected)
