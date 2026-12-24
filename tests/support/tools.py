"""Find the outside tools a test drives, and decide what a missing one means.

On a developer's machine a test whose tool is not installed skips. The dev
container and CI set ``LONGPOLE_REQUIRE_TOOLS=1``: there every tool must be
present, and a missing one fails the test, so a broken image cannot pass.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import NoReturn

import pytest


def missing_tool(reason: str) -> NoReturn:
    """Skip the test, or fail it when ``LONGPOLE_REQUIRE_TOOLS=1``."""
    if os.environ.get("LONGPOLE_REQUIRE_TOOLS") == "1":
        pytest.fail(f"{reason}, and LONGPOLE_REQUIRE_TOOLS=1")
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
