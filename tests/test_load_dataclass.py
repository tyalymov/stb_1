"""``load_dataclass`` builds typed objects from parsed JSON and says where it does not fit."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

import pytest

from longpole.jsonfields import FieldError, load_dataclass


@dataclass(frozen=True, kw_only=True)
class Leaf:
    """A flat record with a default."""

    name: str
    weight: float = 0.0


@dataclass(frozen=True, kw_only=True)
class Tree:
    """One of every kind of field the loader handles."""

    kind: Literal["a", "b"]
    count: int
    flag: bool
    note: str | None
    leaves: tuple[Leaf, ...]
    by_name: dict[str, Leaf]
    free: dict[str, object]
    pairs: tuple[tuple[int, ...], ...] = ()
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def total(self) -> float:
        """Computed, so not a field."""
        return sum(leaf.weight for leaf in self.leaves)


def tree_json() -> dict[str, Any]:
    """A document that fits ``Tree``."""
    return {
        "kind": "a",
        "count": 3,
        "flag": True,
        "note": None,
        "leaves": [{"name": "x", "weight": 2}, {"name": "y"}],
        "by_name": {"p": {"name": "p"}},
        "free": {"anything": [1, {"deep": None}]},
    }


def test_nested_optional_literal_and_tuple_fields_load() -> None:
    """Each annotation yields its own type; defaults fill what the file leaves out."""
    tree = load_dataclass(Tree, tree_json())
    assert tree == Tree(
        kind="a",
        count=3,
        flag=True,
        note=None,
        leaves=(Leaf(name="x", weight=2.0), Leaf(name="y")),
        by_name={"p": Leaf(name="p")},
        free={"anything": [1, {"deep": None}]},
    )
    assert isinstance(tree.leaves[0].weight, float)
    assert tree.total == 2.0


def test_an_optional_field_takes_a_value_too() -> None:
    """``X | None`` is the value when there is one."""
    assert load_dataclass(Tree, {**tree_json(), "note": "hi"}).note == "hi"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"kind": "c"}, r"\$\.kind: must be one of"),
        ({"count": "3"}, r"\$\.count: must be an integer"),
        ({"count": True}, r"\$\.count: must be an integer"),
        ({"flag": 1}, r"\$\.flag: must be a bool"),
        ({"note": 5}, r"\$\.note: must be a str"),
        ({"leaves": {}}, r"\$\.leaves: must be an array"),
        ({"leaves": [{"name": "x"}, {"name": 4}]}, r"\$\.leaves\[1\]\.name: must be a str"),
        ({"leaves": [{"name": "x", "weight": "w"}]}, r"\$\.leaves\[0\]\.weight: must be a number"),
        ({"by_name": {"p": {}}}, r"\$\.by_name\.p: missing field 'name'"),
        ({"by_name": []}, r"\$\.by_name: must be an object"),
        ({"pairs": [[1, "2"]]}, r"\$\.pairs\[0\]\[1\]: must be an integer"),
        ({"surprise": 1}, r"\$: unknown field 'surprise'"),
    ],
)
def test_a_misfit_names_its_path(change: dict[str, Any], message: str) -> None:
    """The error starts with where in the document the value sits."""
    with pytest.raises(FieldError, match=message):
        load_dataclass(Tree, {**tree_json(), **change})


def test_a_missing_field_without_a_default_is_named() -> None:
    """Only fields with a default may be left out."""
    document = tree_json()
    del document["count"]
    with pytest.raises(FieldError, match=r"\$: missing field 'count'"):
        load_dataclass(Tree, document)


def test_the_top_level_must_be_an_object() -> None:
    """A list is not a dataclass."""
    with pytest.raises(FieldError, match=r"\$: must be an object"):
        load_dataclass(Tree, [])


def test_a_type_the_loader_does_not_know_is_a_programming_error() -> None:
    """A set field is the class author's mistake, not the file's."""

    @dataclass(frozen=True, kw_only=True)
    class Odd:
        things: set[int]

    message = "$.things: cannot load a field of type set[int]"
    with pytest.raises(TypeError, match=re.escape(message)):
        load_dataclass(Odd, {"things": []})
