"""``load_dataclass`` builds typed objects from parsed JSON and says where it does not fit."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import pytest

from longpole.jsonfields import FieldError, load_dataclass


@dataclass(frozen=True, kw_only=True)
class Record:
    """One of every kind of field the loader handles."""

    name: str
    count: int
    note: str | None
    free: dict[str, object] | None = None
    tags: tuple[str, ...] = ()


def record_json() -> dict[str, Any]:
    """A document that fits ``Record``."""
    return {"name": "x", "count": 3, "note": None, "free": {"anything": [1, {"deep": None}]}}


def test_each_field_loads_and_defaults_fill_what_the_file_leaves_out() -> None:
    """Each annotation yields its own type; a dict stays as parsed."""
    assert load_dataclass(Record, {**record_json(), "note": "hi", "tags": ["a"]}) == Record(
        name="x", count=3, note="hi", free={"anything": [1, {"deep": None}]}, tags=("a",)
    )
    assert load_dataclass(Record, {"name": "x", "count": 3, "note": None}).tags == ()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"count": "3"}, r"\$\.count: must be an integer"),
        ({"count": True}, r"\$\.count: must be an integer"),
        ({"note": 5}, r"\$\.note: must be a str"),
        ({"tags": {}}, r"\$\.tags: must be an array"),
        ({"tags": ["a", 4]}, r"\$\.tags\[1\]: must be a str"),
        ({"free": []}, r"\$\.free: must be an object"),
        ({"surprise": 1}, r"\$: unknown field 'surprise'"),
    ],
)
def test_a_misfit_names_its_path(change: dict[str, Any], message: str) -> None:
    """The error starts with where in the document the value sits."""
    with pytest.raises(FieldError, match=message):
        load_dataclass(Record, {**record_json(), **change})


def test_a_missing_field_without_a_default_is_named() -> None:
    """Only fields with a default may be left out."""
    document = record_json()
    del document["count"]
    with pytest.raises(FieldError, match=r"\$: missing field 'count'"):
        load_dataclass(Record, document)


def test_the_top_level_must_be_an_object() -> None:
    """A list is not a dataclass."""
    with pytest.raises(FieldError, match=r"\$: must be an object"):
        load_dataclass(Record, [])


def test_a_type_the_loader_does_not_know_is_a_programming_error() -> None:
    """A set field is the class author's mistake, not the file's."""

    @dataclass(frozen=True, kw_only=True)
    class Odd:
        things: set[int]

    message = "$.things: cannot load a field of type set[int]"
    with pytest.raises(TypeError, match=re.escape(message)):
        load_dataclass(Odd, {"things": []})
