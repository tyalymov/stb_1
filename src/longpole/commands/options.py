"""Options several commands share, declared once so their help and names agree."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter, Token

from longpole.output import OutputFormat

DEFAULT_STORE = Path(".longpole")
"""The store for local work when ``--store`` is not given; CI passes the path explicitly."""

StorePath = Annotated[
    Path,
    Parameter(name="--store", help="store to read from and write to (default: ./.longpole)"),
]
"""``--store PATH``; the commands default it to :data:`DEFAULT_STORE`, nothing else is guessed."""

Output = Annotated[
    OutputFormat,
    Parameter(name="--output-format", help="text (the default) for a terminal, json for a program"),
]
"""``--output-format FORMAT``."""

DEFAULT_PLUGIN_MASKS = ""
"""Masks used when ``--plugins`` is not given: no plugin, only the core; the type matches
:data:`PluginMasks`."""

PluginMasks = Annotated[
    str,
    Parameter(
        name="--plugins",
        help=(
            "plugins to run besides the core, comma-separated glob masks; -mask excludes "
            "(default: none); write --plugins=MASKS when the list starts with -"
        ),
    ),
]
"""``--plugins MASKS``; see :mod:`longpole.plugins.masks` for how the masks are read."""


_DURATION = re.compile(r"^(\d+)([mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}


def duration(text: str) -> timedelta:
    """Parse an age such as ``90m``, ``12h`` or ``7d``.

    Raises:
        ValueError: The text is not a number followed by m, h or d.
    """
    match = _DURATION.match(text.strip())
    if match is None:
        raise ValueError(f"{text!r} is not an age like 90m, 12h or 7d")
    return timedelta(seconds=int(match[1]) * _UNIT_SECONDS[match[2]])


def _age(_type: type, tokens: list[Token]) -> timedelta:
    """Adapt :func:`duration` to the converter signature cyclopts calls.

    Raises:
        ValueError: The token is not an age.
    """
    return duration(tokens[0].value)


Age = Annotated[timedelta | None, Parameter(converter=_age, metavar="AGE")]
"""An option such as ``--since 7d``."""
