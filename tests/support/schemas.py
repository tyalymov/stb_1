"""Checking documents against the schemas longpole publishes."""

# jsonschema ships partial type information; only the validator calls are affected.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from importlib import resources
from typing import Any, cast

from jsonschema import Draft202012Validator


def schema_errors(document: object) -> list[str]:
    """Violations of ``run.schema.json``, as messages."""
    text = resources.files("longpole.schemas").joinpath("run.schema.json").read_text("utf-8")
    validator = Draft202012Validator(json.loads(text))
    return [error.message for error in validator.iter_errors(cast(Any, document))]
