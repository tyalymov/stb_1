"""Typed access to parsed JSON documents whose shape is someone else's.

CMake's instrumentation and File API files are plain JSON. ``json.loads``
gives back ``object``-shaped data; these helpers check each field's runtime
type and raise :class:`FieldError` naming the field, so a malformed file is
reported as such instead of surfacing as a ``TypeError`` three calls later.
"""

from __future__ import annotations

import dataclasses
import json
import types
from pathlib import Path
from typing import Any, Literal, TypeVar, Union, cast, get_args, get_origin, get_type_hints

_T = TypeVar("_T")

Json = dict[str, object]
"""A parsed JSON object. The shape is CMake's, so values stay ``object``."""


def load_object(path: Path) -> Json:
    """Read a file as a JSON object.

    Raises:
        FileNotFoundError: ``path`` does not exist.
        FieldError: The content is not UTF-8, not JSON or not a JSON object.
    """
    try:
        document: object = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FieldError(f"not JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise FieldError("not a JSON object")
    # JSON object keys are always strings; the cast only tells the type checker so.
    return cast(Json, document)


def load_dataclass(cls: type[_T], value: object) -> _T:
    """Build a dataclass from parsed JSON, checking every field against its annotation.

    Understands dataclasses, ``tuple[X, ...]``, ``dict[str, X]``, ``X | None``,
    ``Literal``, ``str``, ``int``, ``float`` (an integer is widened), ``bool``
    and ``object``/``Any``, which stay as parsed. A field without a default
    must be present, and a key the class does not declare is refused.
    Properties are not fields, so a class may compute more than it stores.

    Raises:
        FieldError: The value does not fit; the message starts with the path of
            the offending part, such as ``$.sessions[1].kind``.
        TypeError: ``cls`` has a field of a type this loader does not handle.
    """
    return cast(_T, _load(cls, value, "$"))


def _load(annotation: Any, value: object, path: str) -> object:
    """One value against one annotation; see :func:`load_dataclass`."""
    if annotation is Any or annotation is object:
        return value
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        options = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(options) != 1:
            raise TypeError(f"{path}: only 'X | None' unions can be loaded, not {annotation!r}")
        return None if value is None else _load(options[0], value, path)
    if origin is Literal:
        if value not in get_args(annotation):
            raise FieldError(f"{path}: must be one of {get_args(annotation)}, got {value!r}")
        return value
    if origin is tuple:
        return tuple(
            _load(get_args(annotation)[0], item, f"{path}[{index}]")
            for index, item in enumerate(_list(value, path))
        )
    if origin is dict:
        key_type, item_type = get_args(annotation)
        if key_type is not str:
            raise TypeError(f"{path}: object keys are strings, not {key_type!r}")
        return {
            key: _load(item_type, item, f"{path}.{key}")
            for key, item in _object(value, path).items()
        }
    if dataclasses.is_dataclass(annotation):
        return _load_fields(cast(type[Any], annotation), _object(value, path), path)
    return _scalar(annotation, value, path)


def _load_fields(cls: type[Any], document: Json, path: str) -> object:
    """The fields of one dataclass out of one JSON object."""
    hints = get_type_hints(cls)
    unknown = sorted(set(document) - {field.name for field in dataclasses.fields(cls)})
    if unknown:
        raise FieldError(f"{path}: unknown field {unknown[0]!r}")
    kwargs: dict[str, object] = {}
    for field in dataclasses.fields(cls):
        if field.name in document:
            kwargs[field.name] = _load(
                hints[field.name], document[field.name], f"{path}.{field.name}"
            )
        elif field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING:
            raise FieldError(f"{path}: missing field {field.name!r}")
    return cls(**kwargs)


def _scalar(annotation: Any, value: object, path: str) -> object:
    """A string, a number or a boolean."""
    if annotation is float:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise FieldError(f"{path}: must be a number, got {value!r}")
        return float(value)
    if annotation is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise FieldError(f"{path}: must be an integer, got {value!r}")
        return value
    if annotation in (str, bool):
        if not isinstance(value, annotation):
            raise FieldError(f"{path}: must be a {annotation.__name__}, got {value!r}")
        return value
    raise TypeError(f"{path}: cannot load a field of type {annotation!r}")


def _list(value: object, path: str) -> list[object]:
    if not isinstance(value, list):
        raise FieldError(f"{path}: must be an array, got {value!r}")
    return cast(list[object], value)


def _object(value: object, path: str) -> Json:
    if not isinstance(value, dict):
        raise FieldError(f"{path}: must be an object, got {value!r}")
    return cast(Json, value)


class FieldError(Exception):
    """A field is missing or has the wrong type.

    Readers catch it at their public boundary and re-raise their own error
    type (``IndexFormatError``, ``SnippetFormatError``, ``FileApiError``)
    with the file the document came from, so callers never see this one.
    """


class Fields:
    """Typed access to the fields of a parsed JSON object.

    Each accessor checks the runtime type and raises :class:`FieldError`
    naming the field, so a malformed file is reported as such rather than as
    a stray ``TypeError`` later.
    """

    def __init__(self, document: Json) -> None:
        """Wrap a document."""
        self._document = document

    def string(self, key: str) -> str:
        """A required string field.

        Raises:
            FieldError: When the field is missing or not a string.
        """
        value = self._document.get(key)
        if not isinstance(value, str):
            raise FieldError(f"field {key!r} must be a string, got {value!r}")
        return value

    def optional_string(self, key: str) -> str | None:
        """A string field that may be absent or ``null``.

        Raises:
            FieldError: When the field is present but not a string.
        """
        value = self._document.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise FieldError(f"field {key!r} must be a string, got {value!r}")
        return value

    def integer(self, key: str) -> int:
        """A required integer field.

        Raises:
            FieldError: When the field is missing or not an integer.
        """
        value = self._document.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise FieldError(f"field {key!r} must be an integer, got {value!r}")
        return value

    def optional_int(self, key: str) -> int | None:
        """An integer field that may be absent or ``null``.

        Raises:
            FieldError: When the field is present but not an integer.
        """
        value = self._document.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise FieldError(f"field {key!r} must be an integer, got {value!r}")
        return value

    def optional_bool(self, key: str) -> bool | None:
        """A boolean field that may be absent.

        Raises:
            FieldError: When the field is present but not a boolean.
        """
        value = self._document.get(key)
        if value is None:
            return None
        if not isinstance(value, bool):
            raise FieldError(f"field {key!r} must be a boolean, got {value!r}")
        return value

    def number(self, key: str) -> float:
        """A required numeric field; integers are accepted and widened.

        Raises:
            FieldError: When the field is missing or not a number.
        """
        value = self._document.get(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise FieldError(f"field {key!r} must be a number, got {value!r}")
        return float(value)

    def optional_number(self, key: str) -> float | None:
        """A numeric field that may be absent or ``null``; integers are widened.

        Raises:
            FieldError: When the field is present but not a number.
        """
        if self._document.get(key) is None:
            return None
        return self.number(key)

    def strings(self, key: str) -> tuple[str, ...]:
        """An optional array of strings; absent means empty.

        Raises:
            FieldError: When the field is not an array of strings.
        """
        items = self._optional_list(key)
        if not all(isinstance(item, str) for item in items):
            raise FieldError(f"field {key!r} must be an array of strings")
        return tuple(str(item) for item in items)

    def integers(self, key: str) -> tuple[int, ...]:
        """An optional array of integers; absent means empty.

        Raises:
            FieldError: When the field is not an array of integers.
        """
        items = self._optional_list(key)
        if not all(isinstance(item, int) and not isinstance(item, bool) for item in items):
            raise FieldError(f"field {key!r} must be an array of integers")
        return tuple(int(cast(int, item)) for item in items)

    def object(self, key: str) -> Fields:
        """A required nested object, wrapped for further typed access.

        Raises:
            FieldError: When the field is missing or not an object.
        """
        nested = self.optional_object(key)
        if nested is None:
            raise FieldError(f"field {key!r} must be an object, got null")
        return Fields(nested)

    def optional_object(self, key: str) -> Json | None:
        """A nested object that may be absent or ``null``.

        Raises:
            FieldError: When the field is present but not an object.
        """
        value = self._document.get(key)
        if value is None:
            return None
        if not isinstance(value, dict):
            raise FieldError(f"field {key!r} must be an object, got {value!r}")
        return cast(Json, value)

    def _optional_list(self, key: str) -> list[object]:
        """An array field that may be absent; absent means empty.

        Raises:
            FieldError: When the field is present but not an array.
        """
        value = self._document.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            raise FieldError(f"field {key!r} must be an array, got {value!r}")
        return cast(list[object], value)

    def value(self, key: str) -> object | None:
        """The raw value of a field, for shapes the typed accessors do not cover."""
        return self._document.get(key)

    def objects(self, key: str) -> tuple[Fields, ...]:
        """An optional array of objects, each wrapped; absent means empty.

        Raises:
            FieldError: When the field is not an array of objects.
        """
        items = self._optional_list(key)
        if not all(isinstance(item, dict) for item in items):
            raise FieldError(f"field {key!r} must be an array of objects")
        return tuple(Fields(cast(Json, item)) for item in items)
