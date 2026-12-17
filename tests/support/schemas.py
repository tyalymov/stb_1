"""Checking documents against the schemas longpole publishes."""

# jsonschema ships partial type information; only the validator calls are affected.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from importlib import resources
from typing import Any, cast

from jsonschema import Draft202012Validator
from referencing import Registry, Resource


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
    """Violations of ``report.schema.json``, as messages."""
    return _errors("report.schema.json", document)


def _errors(name: str, document: object) -> list[str]:
    """Violations of one schema that points into the others.

    All three are registered under their ids so the references resolve.
    """
    schema = _schema(name)
    registry: Registry[Any] = Registry().with_resources(  # pyright: ignore[reportUnknownArgumentType]
        (each["$id"], Resource.from_contents(each))
        for each in (_schema("run.schema.json"), _schema("enriched.schema.json"), schema)
    )
    validator = Draft202012Validator(schema, registry=registry)
    return [error.message for error in validator.iter_errors(cast(Any, document))]
