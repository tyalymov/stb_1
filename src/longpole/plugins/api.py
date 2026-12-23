"""What a plugin is, and what each stage gives it.

A plugin module is imported by every command that selects the plugin, so
keep the import cheap: no ``networkx`` or other heavy imports at module
level. The enrich context reaches the graph, which uses ``networkx``,
only through its type, imported for the type checker alone.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, cast, runtime_checkable

from longpole.errors import PluginError
from longpole.graphtypes import (
    EDGE_ENDS,
    NODE_TYPES,
    ActionNode,
    ActionPhase,
    Edge,
    Node,
    Origin,
    Outcome,
    Placement,
    ReadKind,
    Reason,
    ResourceNode,
)
from longpole.paths import RootedPath
from longpole.report import Report, Section
from longpole.run import Command, Run

if TYPE_CHECKING:
    from longpole.export import ExportDraft
    from longpole.graph import ExecutionGraph

PLUGIN_API_VERSION = 1
"""The plugin API this longpole provides; a plugin must declare exactly this."""

ENTRY_POINT_GROUP = "longpole.plugins"
"""Entry point group an installed package registers its plugins in."""

Stage = Literal["enrich", "export"]
"""The stages plugins take part in, in the order they run."""


class EnrichContext:
    """What an enrich plugin gets: the run, and the graph to read and fill.

    The core builds the graph first; then the selected plugins run one after
    another in id order, and each reads what the core and the plugins before
    it added. The core's analysis runs after all of them, so a plugin sees no
    waits. A plugin adds nodes and edges of the model, sets an action's
    outcome, placement and phases, and writes notes and its own ``ext``
    entry, all as :attr:`plugin_id`. It cannot remove anything, change what
    the core recorded, or write a report section.

    A plugin works on a copy of the graph that analyze keeps only if the hook
    returns without an error, so a failed plugin leaves nothing behind. A
    refused write raises :class:`~longpole.errors.PluginError` and changes
    nothing; a read of something missing may raise ``KeyError`` (see
    :meth:`command` and :meth:`ext`). Nodes and edges are frozen, and what :meth:`ext` returns is a
    copy. The run is not copied (see :attr:`run`).
    """

    # Not a dataclass, so dataclasses.replace() cannot make a context that
    # writes as another plugin or as the core.
    __slots__ = ("_graph", "_plugin_id")

    def __init__(self, plugin_id: str, graph: ExecutionGraph) -> None:
        """Make the context of one plugin over the graph it fills."""
        self._plugin_id = plugin_id
        self._graph = graph

    @property
    def plugin_id(self) -> str:
        """The plugin this context was made for; everything it writes is by this plugin."""
        return self._plugin_id

    @property
    def run(self) -> Run:
        """The run: header, path roots, sessions, targets, commands and tests.

        Its ``roots`` classify a path without asking the file system. Every
        plugin gets the same run, and a change to it is not rolled back, so a
        plugin must not change it, the dicts in it included.
        """
        return self._graph.run

    def command(self, id: str) -> Command:
        """The command with this id.

        Raises:
            KeyError: The run has no such command.
        """
        return self._graph.command(id)

    def node(self, id: str) -> Node | None:
        """The node with this id, or ``None``."""
        return self._graph.node(id)

    def nodes(self, type: str) -> tuple[Node, ...]:
        """The nodes of one type, in the order they were added.

        Raises:
            PluginError: The type is not a node type of the model.
        """
        if not isinstance(cast("object", type), str) or type not in NODE_TYPES:
            raise PluginError(f"plugin {self.plugin_id} asked for nodes of unknown type {type!r}")
        return self._graph.nodes(type)

    def edges(
        self, type: str, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """The edges of one type, with this source or target if given, in the order added.

        Raises:
            PluginError: The type is not an edge type of the model.
        """
        if not isinstance(cast("object", type), str) or type not in EDGE_ENDS:
            raise PluginError(f"plugin {self.plugin_id} asked for edges of unknown type {type!r}")
        return self._graph.edges(type, source=source, target=target)

    def ext(self, element: str | Edge, plugin_id: str) -> Mapping[str, object] | None:
        """A copy of one plugin's entry in the ``ext`` of a node (by id) or an edge, or ``None``.

        Raises:
            KeyError: The node or edge does not exist.
        """
        entry = self._graph.ext(element).get(plugin_id)
        return cast("Mapping[str, object] | None", copy.deepcopy(entry))

    def add_node(self, node: ActionNode | ResourceNode) -> None:
        """Add an action or a resource; a resource has an id ``resource:<name>``.

        Targets and files are made through :meth:`target` and :meth:`file`.

        Raises:
            PluginError: The node is of another type, the id is taken, or the
                id, a command id or an attribute is wrong.
        """
        self._graph.add_node(node, by=self.plugin_id)

    def file(self, path: RootedPath) -> str:
        """The id of the node of a file; made, with size and ``generated`` from the run, if new."""
        return self._graph.file(path, by=self.plugin_id)

    def target(self, fileapi_id: str) -> str:
        """The id of the node of a target, made if new.

        Raises:
            PluginError: The run has no target with that File API id.
        """
        return self._graph.target(fileapi_id, by=self.plugin_id)

    def add_edge(
        self,
        type: str,
        source: str,
        target: str,
        *,
        origin: Origin,
        reason: Reason,
        kind: ReadKind | None = None,
    ) -> Edge:
        """Add an edge of a type of the model.

        A ``reads`` edge says how the action read the file in ``kind``; no
        other edge has one.

        ``waited_for`` is not open to plugins: the schedule derives the waits
        after every plugin has run.

        Raises:
            PluginError: The type is ``waited_for``, an end is not a node, the type,
                its ends, the kind or the origin is not allowed, the reason has no
                facts or a fact does not resolve in the run, or the edge (same
                type, source and target) already exists.
        """
        if type == "waited_for":
            raise PluginError(
                f"plugin {self.plugin_id} added a waited_for edge; "
                "the schedule derives the waits after the plugins"
            )
        return self._graph.add_edge(
            type, source, target, origin=origin, reason=reason, kind=kind, by=self.plugin_id
        )

    def set_action(
        self,
        id: str,
        *,
        outcome: Outcome | None = None,
        placement: Placement | None = None,
        phases: tuple[ActionPhase, ...] | None = None,
    ) -> None:
        """Set what is given of an action's outcome, placement and phases; the rest stays.

        Raises:
            PluginError: No action has the id, or a value is not one the model allows.
        """
        self._graph.set_action(
            id, outcome=outcome, placement=placement, phases=phases, by=self.plugin_id
        )

    def set_note(self, element: str | Edge, note: str | None) -> None:
        """Replace the note of a node (by id) or an edge; ``None`` clears it.

        Raises:
            PluginError: The node or edge does not exist, or the note is not text or ``None``.
        """
        self._graph.set_note(element, note, by=self.plugin_id)

    def set_ext(self, element: str | Edge, data: dict[str, object]) -> None:
        """Replace this plugin's entry in the ``ext`` of a node (by id) or an edge.

        The graph keeps a copy, so changing ``data`` later changes nothing.

        Raises:
            PluginError: The node or edge does not exist, or ``data`` cannot be
                written as JSON.
        """
        self._graph.set_ext(element, data, by=self.plugin_id)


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
        """The section with this section id, such as ``core.summary``, or ``None``."""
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
    """A part of longpole that takes part in one stage or both.

    ``id`` names the plugin. ``api_version`` is the plugin API the plugin was
    written for. A plugin takes part in a stage by having the stage's hook, a
    method named after the stage; the hooks are optional.
    """

    id: str
    version: str
    api_version: int


@runtime_checkable
class EnrichHook(Plugin, Protocol):
    """A plugin with the enrich hook: fill the execution graph before the core analyses it.

    ``enrich`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it wrote is kept.
    """

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Add what this plugin knows of the run in ``ctx`` to the graph."""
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
