"""What a plugin is, and what each stage gives it.

A plugin module is imported whenever the plugin is selected, and capture runs
on every build, so keep the import cheap: no ``networkx`` or other heavy
imports at module level. Import only types from here. Builders for heavy objects
will arrive in the contexts of the stages that need them (assemble, enrich).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Generic, Literal, Protocol, TypeVar, runtime_checkable

PLUGIN_API_VERSION = 1
"""The plugin API this longpole provides; a plugin must declare exactly this."""

ENTRY_POINT_GROUP = "longpole.plugins"
"""Entry point group an installed package registers its plugins in."""

Stage = Literal["capture", "assemble", "enrich", "analyze", "export"]
"""The stages of the pipeline, in the order they run."""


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


class Plugin(Protocol):
    """A part of longpole that takes part in one or more stages.

    ``id`` names the plugin; for a capture plugin it is also the directory
    under ``raw/``. ``api_version`` is the plugin API the plugin was written
    for. ``requires`` lists ids of plugins that must be selected with it and
    run before it. A plugin takes part in a stage by having the stage's hook,
    a method named after the stage; the hooks are optional.
    """

    id: str
    version: str
    api_version: int
    requires: tuple[str, ...]


@runtime_checkable
class CaptureHook(Plugin, Protocol):
    """A plugin with the capture hook: store its files for one index.

    ``capture`` writes into ``ctx.raw_dir`` and returns warnings; raising
    means the plugin failed.
    """

    def capture(self, ctx: CaptureContext) -> tuple[str, ...]:
        """Store this plugin's files for the index in ``ctx``."""
        ...


H = TypeVar("H")


@dataclass(frozen=True, kw_only=True)
class StageSpec(Generic[H]):
    """A stage and the hook protocol its plugins implement.

    Attributes:
        name: Stage name.
        hook: Runtime-checkable protocol of the stage's hook.
    """

    name: Stage
    hook: type[H]


CAPTURE = StageSpec(name="capture", hook=CaptureHook)
"""The capture stage."""
