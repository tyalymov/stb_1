"""Checking documents against the schemas longpole publishes and the CMake schemas it vendors."""

# jsonschema ships partial type information; only the validator calls are affected.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from __future__ import annotations

import json
from importlib import resources
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError, best_match
from referencing import Registry, Resource

from longpole.jsonfields import Json

CMakeKind = Literal["query", "index", "snippet"]


def _schema(name: str) -> Any:
    text = resources.files("longpole.schemas").joinpath(name).read_text("utf-8")
    return json.loads(text)


def schema_errors(document: object) -> list[str]:
    """Violations of ``run.schema.json``, as messages."""
    validator = Draft202012Validator(_schema("run.schema.json"))
    return [error.message for error in validator.iter_errors(cast(Any, document))]


def enriched_errors(document: object) -> list[str]:
    """Violations of ``enriched.schema.json``, as messages."""
    return _errors("enriched.schema.json", document)


def report_errors(document: object) -> list[str]:
    """Violations of ``report.schema.json``, as messages.

    No other schema is registered: the report's schema must stand on its own.
    """
    validator = Draft202012Validator(_schema("report.schema.json"))
    return [error.message for error in validator.iter_errors(cast(Any, document))]


def _errors(name: str, document: object) -> list[str]:
    """Violations of one schema that points into the other.

    Both are registered under their ids so the references resolve.
    """
    schema = _schema(name)
    registry: Registry[Any] = Registry().with_resources(
        (each["$id"], Resource.from_contents(each)) for each in (_schema("run.schema.json"), schema)
    )
    validator = Draft202012Validator(schema, registry=registry)
    return [error.message for error in validator.iter_errors(cast(Any, document))]


def cmake_violation(kind: CMakeKind, document: Json) -> str | None:
    """The worst violation of CMake's v1 schema of ``kind``, with its JSON path, or ``None``.

    The schemas are the copies in ``src/longpole/cmake/schemas/``.
    """
    text = resources.files("longpole.cmake.schemas").joinpath(f"{kind}-v1-schema.json")
    validator = Draft202012Validator(json.loads(text.read_text(encoding="utf-8")))
    errors: list[ValidationError] = list(validator.iter_errors(cast(Any, document)))
    if not errors:
        return None
    worst = _most_specific(errors, document)
    location = "/".join(str(part) for part in worst.absolute_path) or "<root>"
    return f"at {location}: {worst.message}"


def _most_specific(errors: list[ValidationError], document: Json) -> ValidationError:
    """Pick the error worth showing.

    The snippet schema is a ``oneOf`` over the data versions 1.0, 1.1 and 1.2, so any
    violation surfaces as "not valid under any of the given schemas" with the whole document
    in the message. The useful error is one level down, in the branch that matches the
    document's own ``version.minor``; when that minor is itself broken, any branch tells the
    same story.
    """
    worst: ValidationError = best_match(errors)
    if worst.validator != "oneOf" or not worst.context:
        return worst
    branch_errors: list[ValidationError] = list(worst.context)
    version = document.get("version")
    minor = cast(dict[str, object], version).get("minor") if isinstance(version, dict) else None
    same_branch = [error for error in branch_errors if error.relative_schema_path[0] == minor]
    return best_match(same_branch or branch_errors)
