"""What a capture plugin is given."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, kw_only=True)
class CaptureContext:
    """What the callback tells a capture plugin about the index it was called for.

    Attributes:
        index: CMake's index file; CMake deletes it when the callbacks return.
        hook: Hook that produced the index.
        build_dir: Build tree, symlinks resolved.
        data_dir: CMake's data directory, which the index's snippet names are relative to.
        snippets: Snippet names the index lists.
        raw_dir: Empty directory the plugin writes its files into.
    """

    index: Path
    hook: str
    build_dir: Path
    data_dir: Path
    snippets: tuple[str, ...]
    raw_dir: Path


class CapturePlugin(Protocol):
    """A part of longpole that stores files for one index at capture time.

    ``id`` names the plugin and the directory it writes under ``raw/``.
    ``capture`` writes into ``ctx.raw_dir`` and returns warnings; raising
    means the plugin failed.
    """

    id: str
    version: str

    def capture(self, ctx: CaptureContext) -> tuple[str, ...]:
        """Store this plugin's files for the index in ``ctx``."""
        ...
