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
from typing import TYPE_CHECKING, Generic, Literal, Protocol, TypeVar, cast, runtime_checkable

from longpole.errors import PluginError
from longpole.graphtypes import ActionNode, Edge, Node, Origin, PluginNode, Reason, node_type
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
    ``ext`` entry and section, and is the author of what it adds. Plugins run
    one after another in the order of the data they declare; what an earlier
    one added can be read. If a plugin fails, all it added and wrote is removed.

    Each graph and section call reads or writes one data type, and it must be
    in the plugin's ``reads`` or ``writes``. The order of the plugins is sound
    only if they read and write what they declare, so a call outside them
    raises :class:`~longpole.errors.PluginError` before it does anything, and
    the plugin fails even if it catches the error. ``ctx.file()`` and
    ``ctx.target()`` make nodes, so they are writes of ``file`` and
    ``target``. Reading a type the plugin writes still needs it in ``reads``.
    The node or edge an ``ext`` call or an edge end names must be of a type
    in ``reads`` or ``writes``.

    What a read returns is a copy: changing it changes nothing in the graph
    or the report, so no plugin can alter another's data past the checks.

    Attributes:
        plugin_id: The plugin this context was made for.
        top: How many entries a "slowest ..." list should hold.
    """

    plugin_id: str
    top: int
    _graph: ExecutionGraph
    _draft: ReportDraft
    _reads: frozenset[str]
    _writes: frozenset[str]
    _violations: list[str]
    """Every call refused so far; the caller fails the plugin for the first one."""

    @property
    def run(self) -> Run:
        """The run: header, path roots, sessions, targets, commands and tests.

        Its ``roots`` classify a path without asking the file system.
        """
        return self._graph.run

    def command(self, id: str) -> Command:
        """The command with this id.

        Raises:
            KeyError: The run has no such command.
        """
        return self._graph.command(id)

    def node(self, id: str) -> Node | None:
        """The node with this id, or ``None``; a read of the node's type.

        A missing node is no read: no type is known, and nothing was seen.
        """
        found = self._graph.node(id)
        if found is None:
            return None
        self._check("reads", found.type)
        return _copied(found)

    def nodes(self, type: str) -> tuple[Node, ...]:
        """The nodes of one type, in the order they were added."""
        self._check("reads", type)
        return tuple(_copied(node) for node in self._graph.nodes(type))

    def edges(
        self, type: str, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """The edges of one type, with this source or target if given, in the order added.

        Only the edge type is a read; the end nodes are not looked at.
        """
        self._check("reads", type)
        return self._graph.edges(type, source=source, target=target)

    def ext(self, element: str | Edge, plugin_id: str) -> Mapping[str, object] | None:
        """One plugin's entry in the ``ext`` of a node (by id) or an edge, or ``None``.

        It is a read of ``ext:<plugin_id>``, and the node or edge must be of a
        type the plugin reads or writes.

        Raises:
            KeyError: The node or edge does not exist.
        """
        self._check("reads", f"ext:{plugin_id}")
        self._check_element(element)
        entry = self._graph.ext(element).get(plugin_id)
        return cast("Mapping[str, object] | None", copy.deepcopy(entry))

    def add_node(self, node: ActionNode | PluginNode) -> None:
        """Add an action, or a node of type ``<plugin id>.<name>`` with an id ``<type>:...``.

        Targets and files are made through :meth:`target` and :meth:`file`.

        Raises:
            PluginError: The id is taken, or the type, the id or a command id is wrong.
        """
        self._check("writes", node.type)
        if isinstance(node, PluginNode):  # the plugin keeps its dict and may change it later
            node = replace(node, attrs=copy.deepcopy(node.attrs))
        self._graph.add_node(self.plugin_id, node)

    def file(self, path: RootedPath) -> str:
        """The id of the node of a file; made, with size and ``generated`` from the run, if new.

        It is a write of ``file`` even when the node exists: whether it does
        depends on the plugins that ran before, and the declaration must not.
        """
        self._check("writes", "file")
        return self._graph.file(self.plugin_id, path)

    def target(self, fileapi_id: str) -> str:
        """The id of the node of a target, made if new; a write of ``target`` all the same.

        Raises:
            ValueError: The run has no target with that File API id.
        """
        self._check("writes", "target")
        return self._graph.target(self.plugin_id, fileapi_id)

    def add_edge(
        self, type: str, source: str, target: str, *, origin: Origin, reason: Reason
    ) -> Edge:
        """Add an edge of a core type or of type ``<plugin id>.<name>``.

        Both ends must be nodes of types the plugin reads or writes.

        Raises:
            PluginError: An end is not a node, the type or origin is not allowed, the
                reason has no facts or a fact does not resolve in the run, or the
                edge (same type, source and target) already exists.
        """
        self._check("writes", type)
        self._check_element(source)
        self._check_element(target)
        return self._graph.add_edge(
            self.plugin_id, type, source, target, origin=origin, reason=reason
        )

    def set_ext(self, element: str | Edge, data: dict[str, object]) -> None:
        """Replace this plugin's entry in the ``ext`` of a node (by id) or an edge.

        The node or edge must be of a type the plugin reads or writes.

        Raises:
            KeyError: The node or edge does not exist.
            ValueError: ``data`` cannot be written as JSON.
        """
        self._check("writes", f"ext:{self.plugin_id}")
        self._check_element(element)
        self._graph.set_ext(self.plugin_id, element, data)

    def section(self, plugin_id: str) -> Section | None:
        """The section an earlier plugin wrote, or ``None``; a read of ``section:<plugin_id>``."""
        self._check("reads", f"section:{plugin_id}")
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
        self._check("writes", f"section:{self.plugin_id}")
        if version < 1:
            raise PluginError(f"plugin {self.plugin_id}: section version {version} is below 1")
        try:
            plain = section_json(data)
        except (TypeError, ValueError) as exc:
            raise PluginError(f"plugin {self.plugin_id}: section data is not JSON: {exc}") from exc
        self._draft.set_section(self.plugin_id, Section(version=version, data=plain))

    def _check(self, verb: Literal["reads", "writes"], type_: str) -> None:
        """Refuse a call outside the plugin's declarations, and remember the refusal.

        Raises:
            PluginError: ``type_`` is not in the plugin's ``reads`` or ``writes``, as ``verb`` says.
        """
        declared = self._reads if verb == "reads" else self._writes
        if type_ not in declared:
            self._refuse(f'plugin {self.plugin_id} {verb} "{type_}", which is not in its {verb}')

    def _check_element(self, element: str | Edge) -> None:
        """Refuse a node or an edge of a type the plugin neither reads nor writes.

        A node's type comes from its id, so the outcome is the same whether
        or not the node exists yet, whatever the plugins before it did.

        Raises:
            PluginError: The type is in neither ``reads`` nor ``writes``.
        """
        if isinstance(element, Edge):
            type_, name = element.type, f"an edge of type {element.type}"
        else:
            type_ = node_type(element)
            name = f'node "{element}" of type {type_}'
        if type_ not in self._reads and type_ not in self._writes:
            self._refuse(
                f'plugin {self.plugin_id} uses {name}; declare "{type_}" in its reads or writes'
            )

    def _refuse(self, message: str) -> None:
        """Remember the refusal, so the plugin fails even if it catches the error.

        Raises:
            PluginError: Always, with ``message``.
        """
        self._violations.append(message)
        raise PluginError(message)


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
    """A part of longpole that takes part in one stage or both.

    ``id`` names the plugin. ``api_version`` is the plugin API the plugin was
    written for. A plugin takes part in a stage by having the stage's hook, a
    method named after the stage; the hooks are optional. A plugin with the
    analyze hook also declares the data types it reads and writes, as
    :class:`AnalyzeHook` says.
    """

    id: str
    version: str
    api_version: int


@runtime_checkable
class AnalyzeHook(Plugin, Protocol):
    """A plugin with the analyze hook: add to the execution graph and write a section.

    ``analyze`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it added or wrote is kept.

    ``reads`` and ``writes`` are the data types the plugin reads and writes:
    core node and edge types, its own ``<id>.<name>`` types, ``section:<id>``
    and ``ext:<id>``. Writers of a type run before its readers (see
    :func:`longpole.plugins.engine.order`).
    """

    reads: tuple[str, ...]
    writes: tuple[str, ...]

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


ANALYZE = StageSpec(name="analyze", hook=AnalyzeHook)
"""The analyze stage."""


EXPORT = StageSpec(name="export", hook=ExportHook)
"""The export stage."""
