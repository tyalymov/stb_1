"""Find the outside tools a test drives, and decide what a missing one means.

On a developer's machine a test whose tool is not installed skips. The dev
image sets ``LONGPOLE_REQUIRE_TOOLS=1``, and CI runs in the image: there
every tool must be present, and a missing one fails the test, so a broken
image cannot pass.
Any value other than an empty string or ``0`` turns the switch on, so a
typo such as ``true`` cannot turn it off.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import NoReturn

import pytest


def missing_tool(reason: str) -> NoReturn:
    """Skip the test, or fail it when ``LONGPOLE_REQUIRE_TOOLS`` is set and not ``0``."""
    switch = os.environ.get("LONGPOLE_REQUIRE_TOOLS", "")
    if switch not in ("", "0"):
        pytest.fail(f"{reason}, and LONGPOLE_REQUIRE_TOOLS={switch}")
    pytest.skip(reason)


def require_tool(name: str) -> Path:
    """Return the absolute path of ``name`` on ``PATH``, or treat it as a missing tool.

    Symlinks stay as they are: a compiler driver such as ``clang++`` picks its
    mode from the name it was started under.
    """
    found = shutil.which(name)
    if found is None:
        missing_tool(f"{name} not on PATH")
    return Path(found).absolute()
