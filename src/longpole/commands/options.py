"""Options several commands share, declared once so their help and names agree."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Annotated

from cyclopts import Parameter, Token

from longpole.output import OutputFormat

Output = Annotated[
    OutputFormat,
    Parameter(name="--output-format", help="text (the default) for a terminal, json for a program"),
]
"""``--output-format FORMAT``."""

_DURATION = re.compile(r"^(\d+)([mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}
_LONGEST = timedelta(days=36500)
"""The longest age taken; now minus a much longer one is before the year 1."""


def duration(text: str) -> timedelta:
    """Parse an age such as ``90m``, ``12h`` or ``7d``.

    Raises:
        ValueError: The text is not a number followed by m, h or d, or it is longer than
            100 years.
    """
    match = _DURATION.match(text.strip())
    if match is None:
        raise ValueError(f"{text!r} is not an age like 90m, 12h or 7d")
    seconds = int(match[1]) * _UNIT_SECONDS[match[2]]
    if seconds > _LONGEST.total_seconds():
        raise ValueError(f"{text!r} is longer than 100 years (36500d)")
    return timedelta(seconds=seconds)


def _age(_type: type, tokens: list[Token]) -> timedelta:
    """Adapt :func:`duration` to the converter signature cyclopts calls.

    Raises:
        ValueError: The token is not an age.
    """
    return duration(tokens[0].value)


Age = Annotated[timedelta, Parameter(converter=_age, metavar="AGE")]
"""An option such as ``--older-than 30d``."""
