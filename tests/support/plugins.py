"""Plugins for tests: an analyze plugin made in place, or a package with a real dist-info."""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from longpole.plugins.api import AnalyzeContext


def _nothing(ctx: AnalyzeContext) -> None:
    """A hook body that reads and writes nothing."""
    del ctx


@dataclass
class Probe:
    """A plugin whose analyze hook runs a function of the test and counts the calls.

    ``body`` may return the warnings; ``None`` means none.
    """

    id: str
    body: Callable[[AnalyzeContext], object] = _nothing
    # Any: some tests give a declaration of the wrong type on purpose.
    reads: Any = ()
    writes: Any = ()
    version: str = "1"
    api_version: int = 1
    calls: int = 0

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Run the test's body and count the call."""
        self.calls += 1
        result = self.body(ctx)
        return () if result is None else cast("tuple[str, ...]", result)


def plugin_source(
    plugin_id: str,
    *,
    api_version: int = 1,
    reads: tuple[str, ...] = (),
    writes: tuple[str, ...] = (),
    hook: bool = True,
) -> str:
    """Source of a plugin module whose analyze hook, if it has one, does nothing."""
    source = f"""
class Probe:
    id = {plugin_id!r}
    version = "1.0"
    api_version = {api_version!r}
    reads = {reads!r}
    writes = {writes!r}
"""
    if hook:
        source += """
    def analyze(self, ctx):
        return ()
"""
    return source + "\n\nPLUGIN = Probe()\n"


def install_plugin(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plugin_id: str,
    source: str,
    dist: str = "acme_probe",
) -> str:
    """Write a package registering ``plugin_id`` under ``longpole.plugins``; return its module.

    The module and a ``<dist>-1.0.dist-info`` go under ``root``, which is put
    on ``sys.path`` for the test, so ``importlib.metadata`` finds the entry
    point the way it finds an installed one. The module name is unique per
    call, so a module that stays in ``sys.modules`` cannot leak into another test.
    """
    module = f"lp_plugin_{uuid.uuid4().hex}"
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{module}.py").write_text(source, encoding="utf-8")
    info = root / f"{dist}-1.0.dist-info"
    info.mkdir(exist_ok=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {dist}\nVersion: 1.0\n", encoding="utf-8"
    )
    entry_points = info / "entry_points.txt"
    existing = entry_points.read_text(encoding="utf-8") if entry_points.exists() else ""
    if not existing:
        existing = "[longpole.plugins]\n"
    entry_points.write_text(existing + f"{plugin_id} = {module}:PLUGIN\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))  # pyright: ignore[reportUnknownMemberType]
    importlib.invalidate_caches()
    return module
