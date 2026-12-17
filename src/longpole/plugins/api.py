"""What a plugin is, and what each stage gives it.

A plugin module is imported whenever the plugin is selected, and capture runs
on every build, so keep the import cheap: no ``networkx`` or other heavy
imports at module level. The enrich and analyze contexts reach the graph, which
uses ``networkx``, only through its type, imported for the type checker alone.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Generic, Literal, Protocol, TypeVar, cast, runtime_checkable

from longpole.enriched import ActionNode, Edge, Enriched, Node, Origin, PluginNode, Reason
from longpole.errors import PluginError
from longpole.model import Manifest
from longpole.paths import PathRoots, RootedPath
from longpole.report import Report, ReportDraft, Section, section_json
from longpole.run import Attachment, Command, Run, RunDraft, RunRecords, SessionKind

if TYPE_CHECKING:
    from longpole.export import ExportDraft
    from longpole.graph import ExecutionGraph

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


def _known(directory: str | None) -> tuple[str, ...]:
    return () if directory is None else (directory,)


@dataclass(frozen=True, kw_only=True)
class EnrichContext:
    """What an enrich plugin gets: the run, read-only, and a checked way to add to the graph.

    Every call acts as :attr:`plugin_id`, so a plugin can write only its own
    ``ext`` entry and is the author of what it adds. Plugins run one after
    another; what an earlier one added can be read. If a plugin fails, all it
    added and wrote is removed.

    Attributes:
        plugin_id: The plugin this context was made for.
        run: The run being enriched.
        store_root: The store; attachment paths are relative to it.
    """

    plugin_id: str
    run: Run
    store_root: Path
    _graph: ExecutionGraph

    @property
    def roots(self) -> PathRoots:
        """The path roots as assemble knew them; classifying a path never asks the file system."""
        header = self.run.run
        return PathRoots(
            source=header.source_spellings or _known(header.source_root),
            build=header.build_spellings or _known(header.build_dir),
            resolve=False,
        )

    def add_node(self, node: ActionNode | PluginNode) -> None:
        """Add an action, or a node of type ``<plugin id>.<name>`` with an id ``<type>:...``.

        Targets and files are made through :meth:`target` and :meth:`file`.

        Raises:
            PluginError: The id is taken, or the type, the id or a command id is wrong.
        """
        self._graph.add_node(self.plugin_id, node)

    def file(self, path: RootedPath) -> str:
        """The id of the node of a file; made, with size and ``generated`` from the run, if new."""
        return self._graph.file(self.plugin_id, path)

    def target(self, fileapi_id: str) -> str:
        """The id of the node of a target, made if new.

        Raises:
            ValueError: The run has no target with that File API id.
        """
        return self._graph.target(self.plugin_id, fileapi_id)

    def add_edge(
        self, type: str, source: str, target: str, *, origin: Origin, reason: Reason
    ) -> Edge:
        """Add an edge of a core type or of type ``<plugin id>.<name>``.

        Raises:
            PluginError: An end is not a node, the type or origin is not allowed, the
                reason has no facts or a fact does not resolve in the run, or the
                edge (same type, source and target) already exists.
        """
        return self._graph.add_edge(
            self.plugin_id, type, source, target, origin=origin, reason=reason
        )

    def set_ext(self, element: str | Edge, data: dict[str, object]) -> None:
        """Replace this plugin's entry in the ``ext`` of a node (by id) or an edge.

        Raises:
            KeyError: The node or edge does not exist.
            ValueError: ``data`` cannot be written as JSON.
        """
        self._graph.set_ext(self.plugin_id, element, data)

    def ext(self, element: str | Edge) -> Mapping[str, object]:
        """The ``ext`` of a node or edge, every plugin's entry.

        Raises:
            KeyError: The node or edge does not exist.
        """
        return self._graph.ext(element)

    def node(self, id: str) -> Node | None:
        """The node with this id, or ``None``."""
        return self._graph.node(id)

    def nodes(self, type: str | None = None) -> tuple[Node, ...]:
        """Every node, or those of one type, in the order they were added."""
        return self._graph.nodes(type)

    def edges(
        self, type: str | None = None, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """Every edge matching the filters, in the order they were added."""
        return self._graph.edges(type, source=source, target=target)

    def attachments(self, kind: str | None = None) -> tuple[Attachment, ...]:
        """The run's attachments, or those of one kind."""
        return tuple(a for a in self.run.attachments if kind is None or a.kind == kind)

    def attachment_path(self, id: str) -> Path:
        """Where an attachment's file is.

        Raises:
            KeyError: No attachment has this id.
            FileNotFoundError: The file is gone, for instance after the capture was pruned.
        """
        found = next((a for a in self.run.attachments if a.id == id), None)
        if found is None:
            raise KeyError(id)
        path = self.store_root / found.path
        if not path.is_file():
            raise FileNotFoundError(f"attachment {id} points at {path}, which does not exist")
        return path


@dataclass(frozen=True, kw_only=True)
class AnalyzeContext:
    """What an analyze plugin gets: the enriched run, read-only, and one section to write.

    Plugins run one after another; the section of an earlier one can be read,
    and a plugin that needs it requires that plugin. If a plugin fails, its
    section is removed.

    Attributes:
        plugin_id: The plugin this context was made for.
        enriched: The enriched run being analyzed.
        top: How many entries a "slowest ..." list should hold.
    """

    plugin_id: str
    enriched: Enriched
    top: int
    _graph: ExecutionGraph
    _draft: ReportDraft

    def node(self, id: str) -> Node | None:
        """The node with this id, or ``None``."""
        return self._graph.node(id)

    def nodes(self, type: str | None = None) -> tuple[Node, ...]:
        """Every node, or those of one type, in the order they were added."""
        return self._graph.nodes(type)

    def edges(
        self, type: str | None = None, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """Every edge matching the filters, in the order they were added."""
        return self._graph.edges(type, source=source, target=target)

    def ext(self, element: str | Edge) -> Mapping[str, object]:
        """The ``ext`` of a node or edge, every plugin's entry.

        Raises:
            KeyError: The node or edge does not exist.
        """
        return self._graph.ext(element)

    def command(self, id: str) -> Command:
        """The command with this id.

        Raises:
            KeyError: The run has no such command.
        """
        return self._graph.command(id)

    def section(self, plugin_id: str) -> Section | None:
        """The section an earlier analyzer wrote, or ``None``; require the plugin to rely on it."""
        return self._draft.section(plugin_id)

    def set_section(self, data: object, *, version: int) -> None:
        """Write this plugin's section: a dataclass or a plain JSON value, and its data version.

        Raises:
            PluginError: The plugin already wrote its section, ``version`` is
                below 1, or the data cannot be written as JSON.
        """
        if version < 1:
            raise PluginError(f"plugin {self.plugin_id}: section version {version} is below 1")
        try:
            plain = section_json(data)
        except (TypeError, ValueError) as exc:
            raise PluginError(f"plugin {self.plugin_id}: section data is not JSON: {exc}") from exc
        self._draft.set_section(self.plugin_id, Section(version=version, data=plain))


@dataclass(frozen=True, kw_only=True)
class ExportContext:
    """What an export plugin gets: the report, read-only, and a way to render it.

    A plugin is called once for each format it lists in ``formats``, or for
    every format when it lists none (see :class:`ExportHook`), so a plugin
    without ``formats`` returns without touching the context for a format it
    does not handle. A format made of
    sections (``terminal``, ``markdown``) is put together by longpole: a
    plugin gives the text of the sections it knows how to draw with
    :meth:`render`, and every other section gets a generic key and value tree.
    A format that is one document (``perfetto``) is written whole with
    :meth:`write`.

    Attributes:
        plugin_id: The plugin this context was made for.
        report: The report being exported.
        format: The format asked for.
        rows: How many rows a table or list may have, or ``None`` for all. The
            export shrinks it, and calls the plugins again, when a text format
            has to fit a size limit.
    """

    plugin_id: str
    report: Report
    format: str
    rows: int | None
    _out: ExportDraft

    def section(self, plugin_id: str) -> Section | None:
        """The section an analyzer wrote, or ``None`` if it wrote none."""
        return self.report.sections.get(plugin_id)

    def render(self, section: str, text: str) -> None:
        """Draw one section of a text format; longpole places the text in display order.

        Raises:
            PluginError: The report has no such section, another plugin (or
                this one) already drew it, or the format is one document.
        """
        self._out.render(self.plugin_id, section, text)

    def write(self, text: str) -> None:
        """Write the whole document of a one-document format.

        Raises:
            PluginError: The format is made of sections, or a plugin already
                wrote the document.
        """
        self._out.write(self.plugin_id, text)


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


@runtime_checkable
class EnrichHook(Plugin, Protocol):
    """A plugin with the enrich hook: add nodes, edges and ext to the execution graph.

    ``enrich`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it added is kept.
    """

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Add this plugin's part of the graph described by ``ctx``."""
        ...


@runtime_checkable
class AnalyzeHook(Plugin, Protocol):
    """A plugin with the analyze hook: write one section of the report.

    ``analyze`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and its section is not kept.
    """

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Write this plugin's section for the run in ``ctx``."""
        ...


@runtime_checkable
class ExportHook(Plugin, Protocol):
    """A plugin with the export hook: draw report sections, or write a whole document.

    ``export`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it drew is kept.

    A plugin may also have ``formats: tuple[str, ...]``, the formats it draws.
    The export stage calls it, and counts its outcome toward the exit code, only
    for those formats. It is not part of this protocol, so that a plugin
    without it is still recognised: such a plugin is called for every format.
    """

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Draw this plugin's part of ``ctx.format``."""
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


ENRICH = StageSpec(name="enrich", hook=EnrichHook)
"""The enrich stage."""


ANALYZE = StageSpec(name="analyze", hook=AnalyzeHook)
"""The analyze stage."""


EXPORT = StageSpec(name="export", hook=ExportHook)
"""The export stage."""
