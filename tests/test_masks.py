"""Plugin masks: comma-separated globs, left to right, a leading minus removes."""

from __future__ import annotations

import re

import pytest

from longpole.errors import UsageError
from longpole.plugins.masks import parse_masks, select

IDS = ["acme.actions", "acme.ctest", "clang", "clang.timing"]


def test_masks_are_split_on_commas_and_trimmed() -> None:
    """Spaces around a comma are harmless; the masks come out in order."""
    assert parse_masks("acme.*, -acme.ctest ,clang") == ("acme.*", "-acme.ctest", "clang")


def test_an_empty_value_is_no_masks() -> None:
    """The default of --plugins: nothing chosen."""
    assert parse_masks("") == ()


@pytest.mark.parametrize("text", [",", "a,,b", "a,", "-", "a,-", 'a"b', "a b"])
def test_bad_masks_are_usage_errors(text: str) -> None:
    """An empty item, a bare minus, a quote or a space inside a mask is refused."""
    with pytest.raises(UsageError, match=re.escape(f"--plugins {text!r}")):
        parse_masks(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("acme.*", ["acme.actions", "acme.ctest"]),
        ("*", sorted(IDS)),
        ("acme.*,-acme.ctest", ["acme.actions"]),
        ("-acme.ctest,acme.*", ["acme.actions", "acme.ctest"]),
        ("acme.*,clang", ["acme.actions", "acme.ctest", "clang"]),
        ("clang*,-*.timing", ["clang"]),
        ("acme.act?ons", ["acme.actions"]),
        ("nothing", []),
        ("ACME.*", []),
    ],
)
def test_select_applies_masks_left_to_right(text: str, expected: list[str]) -> None:
    """Plain masks add, minus masks remove from what is chosen so far; case counts."""
    assert select(parse_masks(text), IDS) == tuple(expected)
