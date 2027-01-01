"""The tools the tests need on the machine."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest


def require_tool(name: str) -> Path:
    """Fail the test when ``name`` is not on ``PATH``.

    Symlinks stay as they are: a compiler driver such as ``clang++`` picks its
    mode from the name it was started under.
    """
    found = shutil.which(name)
    if found is None:
        pytest.fail(f"{name} not on PATH")
    return Path(found).absolute()
