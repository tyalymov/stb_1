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
    """Violations of ``enriched.schema.json``, as messages.

    The schema points into ``run.schema.json`` for the parts it carries, so
    both are registered under their ids.
    """
    run, enriched = _schema("run.schema.json"), _schema("enriched.schema.json")
    registry: Registry[Any] = Registry().with_resources(  # pyright: ignore[reportUnknownArgumentType]
        (schema["$id"], Resource.from_contents(schema)) for schema in (run, enriched)
    )
    validator = Draft202012Validator(enriched, registry=registry)
    return [error.message for error in validator.iter_errors(cast(Any, document))]
