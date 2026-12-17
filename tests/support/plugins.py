"""Installing a plugin package into a test: a real dist-info on ``sys.path``."""

from __future__ import annotations

import importlib
import uuid
from pathlib import Path

import pytest


def plugin_source(
    plugin_id: str,
    *,
    api_version: int = 1,
    requires: tuple[str, ...] = (),
    hook: bool = True,
) -> str:
    """Source of a plugin module whose capture hook writes ``probe.txt`` into its raw directory."""
    source = f"""
class Probe:
    id = {plugin_id!r}
    version = "1.0"
    api_version = {api_version!r}
    requires = {requires!r}
"""
    if hook:
        source += """
    def capture(self, ctx):
        (ctx.raw_dir / "probe.txt").write_text("probe", encoding="utf-8")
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
