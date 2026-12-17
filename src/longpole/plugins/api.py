"""What a plugin is, and what each stage gives it.

A plugin module is imported whenever the plugin is selected, and capture runs
on every build, so keep the import cheap: no ``networkx`` or other heavy
imports at module level. Import only types from here. Builders for heavy objects
will arrive in the contexts of the stages that need them (assemble, enrich).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Generic, Literal, Protocol, TypeVar, cast, runtime_checkable

from longpole.model import Manifest
from longpole.paths import PathRoots
from longpole.run import RunDraft, RunRecords, SessionKind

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


@dataclass(frozen=True, kw_only=True)
class CaptureInput:
    """One selected capture, as an assemble plugin sees it.

    Attributes:
        kind: Session kind the capture makes.
        capture_id: Store id of the capture.
        manifest: The capture's manifest.
        raw_dir: ``raw/<plugin id>/`` of the capture, for the plugin the context
            belongs to; may not exist.
    """

    kind: SessionKind
    capture_id: str
    manifest: Manifest
    raw_dir: Path


@dataclass(frozen=True, kw_only=True)
class AssembleContext:
    """What an assemble plugin gets: the selected captures and a narrow way to write the run.

    A plugin writes only its own ``ext`` entry and attachments, so plugins have
    equal rights whatever their origin. The records (sessions, targets, commands,
    tests) come from the one plugin that understands the captures, ``core.cmake``;
    a plugin that needs command ids requires it and reads :meth:`records`.

    Attributes:
        plugin_id: The plugin this context was made for.
        run_id: Id the run will have.
        store_root: The store; attachment paths are relative to it.
        captures: The selected captures in pipeline order.
        roots: Path roots, fixed before any plugin runs.
    """

    plugin_id: str
    run_id: str
    store_root: Path
    captures: tuple[CaptureInput, ...]
    roots: PathRoots
    _draft: RunDraft

    def records(self) -> RunRecords | None:
        """Records set by an earlier plugin, or ``None``."""
        return self._draft.records()

    def set_records(self, records: RunRecords) -> None:
        """Hand over the records of the run; ``core.cmake`` does this.

        Raises:
            PluginError: Another plugin, or this one, already set them.
        """
        self._draft.set_records(self.plugin_id, records)

    def set_ext(self, data: dict[str, object]) -> None:
        """Replace this plugin's entry under ``ext``; no other entry can be written.

        The data is checked here, while the plugin is still the one running, so
        that data JSON cannot hold fails this plugin and not the write of the run.

        Raises:
            ValueError: ``data`` cannot be written as JSON.
        """
        try:
            text = json.dumps(data)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"ext data of plugin {self.plugin_id} is not JSON: {exc}") from exc
        self._draft.set_ext(self.plugin_id, cast(dict[str, object], json.loads(text)))

    def attach(self, file: Path, *, kind: str, command: str | None = None) -> str:
        """Point the run at a file in this plugin's ``raw/`` directory of a selected capture.

        Nothing is copied; the run keeps the path relative to the store.
        Returns the attachment id, ``<plugin id>/<n>``.

        Raises:
            ValueError: The file is outside the plugin's own raw directories,
                or ``command`` is not a command of the records.
        """
        resolved = file.resolve()
        if not any(resolved.is_relative_to(c.raw_dir.resolve()) for c in self.captures):
            raise ValueError(f"{file} is outside the raw directories of plugin {self.plugin_id}")
        if command is not None:
            records = self._draft.records()
            if records is None or command not in {c.id for c in records.commands}:
                raise ValueError(f"unknown command {command!r}")
        relative = PurePosixPath(*resolved.relative_to(self.store_root.resolve()).parts)
        return self._draft.attach(self.plugin_id, kind=kind, path=str(relative), command=command).id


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


@runtime_checkable
class AssembleHook(Plugin, Protocol):
    """A plugin with the assemble hook: write its part of the run.

    ``assemble`` writes through ``ctx`` and returns warnings; raising means
    the plugin failed and nothing it wrote is kept.
    """

    def assemble(self, ctx: AssembleContext) -> tuple[str, ...]:
        """Write this plugin's part of the run described by ``ctx``."""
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


ASSEMBLE = StageSpec(name="assemble", hook=AssembleHook)
"""The assemble stage."""
