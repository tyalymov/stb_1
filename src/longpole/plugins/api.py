"""What a plugin is, and what each stage gives it.

A plugin module is imported by every command that selects the plugin, so
keep the import cheap: no ``networkx`` or other heavy imports at module
level. The analyze context reaches the graph, which uses ``networkx``,
only through its type, imported for the type checker alone.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, Protocol, cast, runtime_checkable

from longpole.errors import PluginError
from longpole.graphtypes import (
    ActionNode,
    Edge,
    Node,
    Origin,
    PluginNode,
    ReadKind,
    Reason,
    ResourceNode,
)
from longpole.paths import RootedPath
from longpole.report import Report, ReportDraft, Section, section_json
from longpole.run import Command, Run

if TYPE_CHECKING:
    from longpole.export import ExportDraft
    from longpole.graph import ExecutionGraph

PLUGIN_API_VERSION = 1
"""The plugin API this longpole provides; a plugin must declare exactly this."""

ENTRY_POINT_GROUP = "longpole.plugins"
"""Entry point group an installed package registers its plugins in."""

Stage = Literal["analyze", "export"]
"""The stages plugins take part in, in the order they run."""


@dataclass(frozen=True, kw_only=True)
class AnalyzeContext:
    """What an analyze plugin gets: the run, the graph to read and add to, and one section.

    Every call acts as :attr:`plugin_id`, so a plugin can write only its own
    ``ext`` entry and section, and is the author of what it adds. The core
    builds the graph first; then the selected plugins run one after another
    in id order, and each can read what the core and the plugins before it
    added. The core's analysis runs after all of them, so a plugin cannot read
    the waits or a core section. If a plugin fails, all it added and wrote is
    removed.

    What a graph, ``ext`` or section read returns is a copy: changing it
    changes nothing in the graph or the report. The run is not copied (see
    :attr:`run`).

    Attributes:
        plugin_id: The plugin this context was made for.
        top: How many entries a "slowest ..." list should hold.
    """

    plugin_id: str
    top: int
    _graph: ExecutionGraph
    _draft: ReportDraft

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
        found = self._graph.node(id)
        return None if found is None else _copied(found)

    def nodes(self, type: str) -> tuple[Node, ...]:
        """The nodes of one type, in the order they were added."""
        return tuple(_copied(node) for node in self._graph.nodes(type))

    def edges(
        self, type: str, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """The edges of one type, with this source or target if given, in the order added."""
        return self._graph.edges(type, source=source, target=target)

    def ext(self, element: str | Edge, plugin_id: str) -> Mapping[str, object] | None:
        """One plugin's entry in the ``ext`` of a node (by id) or an edge, or ``None``.

        Raises:
            KeyError: The node or edge does not exist.
        """
        entry = self._graph.ext(element).get(plugin_id)
        return cast("Mapping[str, object] | None", copy.deepcopy(entry))

    def add_node(self, node: ActionNode | ResourceNode | PluginNode) -> None:
        """Add an action, a resource, or a node of the plugin's own type.

        A node of its own has the type ``<plugin id>.<name>`` and an id that
        starts with ``<type>:``; a resource has an id ``resource:<name>``.

        Targets and files are made through :meth:`target` and :meth:`file`.

        Raises:
            PluginError: The id is taken, or the type, the id or a command id is wrong.
        """
        if isinstance(node, PluginNode):  # the plugin keeps its dict and may change it later
            node = replace(node, attrs=copy.deepcopy(node.attrs))
        self._graph.add_node(node, by=self.plugin_id)

    def file(self, path: RootedPath) -> str:
        """The id of the node of a file; made, with size and ``generated`` from the run, if new."""
        return self._graph.file(path, by=self.plugin_id)

    def target(self, fileapi_id: str) -> str:
        """The id of the node of a target, made if new.

        Raises:
            ValueError: The run has no target with that File API id.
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
        """Add an edge of a core type or of type ``<plugin id>.<name>``.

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

    def set_ext(self, element: str | Edge, data: dict[str, object]) -> None:
        """Replace this plugin's entry in the ``ext`` of a node (by id) or an edge.

        Raises:
            PluginError: The node or edge does not exist.
            ValueError: ``data`` cannot be written as JSON.
        """
        self._graph.set_ext(element, data, by=self.plugin_id)

    def section(self, plugin_id: str) -> Section | None:
        """The section a plugin before this one wrote, or ``None``."""
        found = self._draft.section(plugin_id)
        if found is None:
            return None
        return Section(version=found.version, data=copy.deepcopy(found.data))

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


def _copied(node: Node) -> Node:
    """The node with its own copy of ``attrs``; the other node types cannot be changed."""
    if isinstance(node, PluginNode):
        return replace(node, attrs=copy.deepcopy(node.attrs))
    return node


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
        """The section with this id, or ``None`` if there is none."""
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
class AnalyzeHook(Plugin, Protocol):
    """A plugin with the analyze hook: add to the execution graph and write a section.

    ``analyze`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it added or wrote is kept.
    """

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add this plugin's part of the graph and write its section, for the run in ``ctx``."""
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
