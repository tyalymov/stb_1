"""The execution graph the core and the plugins build over a run, kept apart from the capture path.

:class:`ExecutionGraph` stores nodes and edges in a ``networkx`` multigraph,
each with its author and the ``ext`` of every plugin. It enforces the rules of
``docs/graph.md`` as things are added or set, and refuses a bad call with
:class:`~longpole.errors.PluginError` before anything changes:

* ids are unique text; a node or an edge has a type of the model, and
  plugins have none of their own;
* an action's fields have values and types of the model, as a plugin's call
  is not type-checked; its id starts with its kind and it names known
  commands, at least one; its outcome, placement and phases are checked the
  same on :meth:`~ExecutionGraph.add_node` and :meth:`~ExecutionGraph.set_action`;
* a resource's id is ``resource:<name>`` and its capacity a whole number of at
  least 1, or ``None``;
* an edge goes between the node types that
  :data:`~longpole.graphtypes.EDGE_ENDS` gives its type;
* a ``reads`` edge has a ``kind`` and a ``waited_for`` edge a ``cause``; no
  other edge has either;
* every edge has a known origin and a reason with facts that lead into the
  run, and there is at most one per type, source and target;
* a target is one of the run's; a note is text or ``None``; a note or ``ext``
  goes only on an element that exists, and ``ext`` is a dict with text keys
  that JSON holds as it is.

The core steps get the graph itself. Each plugin gets a
:class:`GraphContext` over a :meth:`~ExecutionGraph.copy`
of it, kept only if the plugin ends without an error.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast, get_args

import networkx as nx

from longpole.errors import PluginError
from longpole.graphtypes import (
    EDGE_ENDS,
    NODE_TYPES,
    ActionKind,
    ActionNode,
    ActionPhase,
    Edge,
    FileNode,
    Node,
    Origin,
    Outcome,
    PhaseName,
    Placement,
    ReadKind,
    Reason,
    ResourceNode,
    TargetNode,
    WaitCause,
    file_node_id,
    target_node_id,
)
from longpole.paths import Root, RootedPath
from longpole.run import Command, Run, SessionKind

CORE = "core"
"""The author of what the core steps add."""


class ExecutionGraph:
    """Nodes and edges of one analyze pass, with the run they are about.

    Each node and edge is stored with its author (``by``) and its ``ext``,
    one entry per plugin. A method that adds takes the author as ``by``,
    :data:`CORE` unless a plugin acts; the plugin's context fixes it, so a
    plugin cannot write as another.
    """

    def __init__(self, run: Run) -> None:
        """Index the run: what a fact may point at, and what is known about files."""
        # copy() shares every attribute with the copy but the networkx graph, so
        # no attribute here may be mutable.
        self._run = run
        self._graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
        self._added = 0
        self._commands = {command.id: command for command in run.commands}
        self._targets = {target.id for target in run.targets.nodes}
        self._tests = {test.name for test in run.tests}
        self._sessions = {session.kind for session in run.sessions}
        self._sizes: dict[RootedPath, int] = {}
        self._generated: set[RootedPath] = set()
        # The writer that ended last gives a file its size: it is the file as it was left.
        ends: dict[RootedPath, int] = {}
        for command in run.commands:
            end = command.start_ms + command.duration_ms
            for output in command.outputs:
                self._generated.add(output.path)
                if end >= ends.get(output.path, end):
                    ends[output.path] = end
                    self._sizes[output.path] = output.size
        for target in run.targets.nodes:
            self._generated.update(source.path for source in target.sources if source.generated)

    @property
    def run(self) -> Run:
        """The run the graph is about; facts in reasons point into it."""
        return self._run

    def command(self, command_id: str) -> Command:
        """The command with this id.

        Raises:
            KeyError: The run has no such command.
        """
        return self._commands[command_id]

    def add_node(self, node: ActionNode | ResourceNode, *, by: str = CORE) -> None:
        """Add an action or a resource; files and targets come from :meth:`file` and :meth:`target`.

        Raises:
            PluginError: The node is neither an action nor a resource; its id is
                not text or is taken; the note is not text or ``None``; an
                action's kind, session, commands, source or outputs are not
                values of the model, its id does not start with its kind,
                it has no commands or names an unknown one, or its outcome,
                placement or phases break the rules of :meth:`set_action`; a
                resource's id is not ``resource:<name>`` or its capacity is not a
                whole number of at least 1 or ``None``.
        """
        # A plugin's call is not type-checked.
        if not isinstance(cast("object", node), ActionNode | ResourceNode):
            raise PluginError(f"{by} added {node!r}; a plugin adds an ActionNode or a ResourceNode")
        if not isinstance(cast("object", node.id), str):
            raise PluginError(f"{by} added a node with id {node.id!r}; an id is text")
        if self._graph.has_node(node.id):
            raise PluginError(f"{by} added node {node.id!r}, which already exists")
        _check_note(node.note, f"node {node.id!r}", by)
        if isinstance(node, ResourceNode):
            _check_resource(node, by)
        else:
            _check_action(node, by)
            if node.id != node.kind and not node.id.startswith(f"{node.kind}:"):
                raise PluginError(
                    f"{by} added action {node.id!r}; its id starts with its kind {node.kind!r}"
                )
            # Every step after the graph takes an action's span from its commands.
            if not node.commands:
                raise PluginError(f"{by} added action {node.id!r} with no commands")
            unknown = [c for c in node.commands if c not in self._commands]
            if unknown:
                raise PluginError(f"{by} added action {node.id!r} with unknown commands {unknown}")
        self._put(node, by)

    def file(self, path: RootedPath, *, by: str = CORE) -> str:
        """The id of the file's node, creating it from what the run knows of the file.

        Raises:
            PluginError: The path is not a :class:`~longpole.paths.RootedPath` with
                a known root and text as its path.
        """
        if not _is_path(path):
            raise PluginError(f"{by} asked for the file {path!r}; a file is a RootedPath")
        node_id = file_node_id(path)
        if not self._graph.has_node(node_id):
            self._put(
                FileNode(
                    id=node_id,
                    path=path,
                    size=self._sizes.get(path),
                    generated=path in self._generated,
                ),
                by,
            )
        return node_id

    def target(self, fileapi_id: str, *, by: str = CORE) -> str:
        """The id of the target's node, creating it.

        Raises:
            PluginError: The run has no target with that File API id.
        """
        if not isinstance(cast("object", fileapi_id), str) or fileapi_id not in self._targets:
            raise PluginError(f"{by} asked for unknown target {fileapi_id!r}")
        node_id = target_node_id(fileapi_id)
        if not self._graph.has_node(node_id):
            self._put(TargetNode(id=node_id, target=fileapi_id), by)
        return node_id

    def add_edge(
        self,
        type_: str,
        source: str,
        target: str,
        *,
        origin: Origin,
        reason: Reason,
        kind: ReadKind | None = None,
        cause: WaitCause | None = None,
        by: str = CORE,
    ) -> Edge:
        """Add an edge of a type of the model.

        Raises:
            PluginError: An end is not a node; the type is not a key of
                :data:`~longpole.graphtypes.EDGE_ENDS`, or an end has a type it
                does not allow; a ``reads`` edge has no known ``kind``, or another
                edge has one; the same for a ``waited_for`` edge and its
                ``cause``; the origin is unknown; the reason is not a
                :class:`~longpole.graphtypes.Reason` with text and facts as text,
                it has no facts, or a fact does not lead anywhere in the run; the
                edge already exists.
        """
        # A plugin's call is not type-checked.
        if not isinstance(cast("object", type_), str):
            raise PluginError(f"{by} added an edge of type {type_!r}; a type is text")
        for end in (source, target):
            if not self._graph.has_node(end):
                raise PluginError(f"{by} added an edge to unknown node {end!r}")
        ends = EDGE_ENDS.get(type_)
        if ends is None:
            raise PluginError(
                f"{by} added an edge of type {type_!r}; the types are {sorted(EDGE_ENDS)}"
            )
        if any(
            cast(Node, self._graph.nodes[end]["node"]).type not in allowed
            for end, allowed in zip((source, target), ends, strict=True)
        ):
            raise PluginError(
                f"{by} added edge {type_} {source} -> {target}; a {type_} edge goes from "
                f"{' or '.join(sorted(ends[0]))} to {' or '.join(sorted(ends[1]))}"
            )
        if type_ == "reads" and kind not in get_args(ReadKind):
            raise PluginError(
                f"{by} added edge reads {source} -> {target} with kind {kind!r}; "
                f"a reads edge has one of {get_args(ReadKind)}"
            )
        if type_ != "reads" and kind is not None:
            raise PluginError(
                f"{by} added edge {type_} {source} -> {target} with kind {kind!r}; "
                "only a reads edge has a kind"
            )
        if type_ == "waited_for" and cause not in get_args(WaitCause):
            raise PluginError(
                f"{by} added edge waited_for {source} -> {target} with cause {cause!r}; "
                f"a waited_for edge has one of {get_args(WaitCause)}"
            )
        if type_ != "waited_for" and cause is not None:
            raise PluginError(
                f"{by} added edge {type_} {source} -> {target} with cause {cause!r}; "
                "only a waited_for edge has a cause"
            )
        if origin not in get_args(Origin):
            raise PluginError(
                f"{by} added edge {type_} {source} -> {target} with origin {origin!r}; "
                f"it is one of {get_args(Origin)}"
            )
        if not _is_reason(reason):
            raise PluginError(
                f"{by} added edge {type_} {source} -> {target} with reason {reason!r}; "
                "it is a Reason with text and a tuple of facts as text"
            )
        if not reason.facts:
            raise PluginError(
                f"{by} added edge {type_} {source} -> {target} with no facts in its reason"
            )
        for fact in reason.facts:
            if not self._resolves(fact):
                raise PluginError(
                    f"{by} added edge {type_} {source} -> {target}; fact {fact!r} is not in the run"
                )
        if self._graph.has_edge(source, target, key=type_):
            raise PluginError(f"{by} added edge {type_} {source} -> {target} twice")
        edge = Edge(
            type=type_,
            source=source,
            target=target,
            origin=origin,
            reason=reason,
            kind=kind,
            cause=cause,
        )
        self._put_edge(edge, by)
        return edge

    def set_action(
        self,
        action_id: str,
        *,
        outcome: Outcome | None = None,
        placement: Placement | None = None,
        phases: tuple[ActionPhase, ...] | None = None,
        by: str = CORE,
    ) -> None:
        """Set what is given of an action's outcome, placement and phases.

        Every value is checked before the node changes, so a refused call changes nothing.

        Raises:
            PluginError: No action has the id; a value is not one of its type's;
                phases are not a tuple of :class:`~longpole.graphtypes.ActionPhase`,
                a phase name repeats or a duration is not a whole number of at least 0.
        """
        node = self.node(action_id)
        if not isinstance(node, ActionNode):
            raise PluginError(f"{by} set attributes of {action_id!r}, which is not an action")
        changed = replace(
            node,
            outcome=node.outcome if outcome is None else outcome,
            placement=node.placement if placement is None else placement,
            phases=node.phases if phases is None else phases,
        )
        _check_action(changed, by)
        self._graph.nodes[action_id]["node"] = changed

    def set_note(self, element: str | Edge, note: str | None, *, by: str = CORE) -> None:
        """Replace the note of a node (by id) or an edge; ``None`` clears it.

        Raises:
            PluginError: The node or edge does not exist, or the note is not text or ``None``.
        """
        stored = self._written(element, by)
        _check_note(note, _named(element), by)
        field = "edge" if isinstance(element, Edge) else "node"
        stored[field] = replace(stored[field], note=note)

    def set_ext(self, element: str | Edge, data: dict[str, object], *, by: str) -> None:
        """Replace the plugin's entry in the ``ext`` of a node (by id) or an edge.

        The data is copied through JSON, so what cannot be written is refused here.

        Raises:
            PluginError: The node or edge does not exist, or ``data`` is not a
                dict with text top-level keys that JSON can hold (no NaN or
                infinity).
        """
        stored = self._written(element, by)
        # A plugin's call is not type-checked, and JSON would turn a key 1 into "1".
        # Only top-level keys are checked: one inside a nested dict is converted.
        entry = cast("object", data)
        keys = cast("dict[object, object]", entry) if isinstance(entry, dict) else None
        if keys is None or not all(isinstance(key, str) for key in keys):
            raise PluginError(f"{by} wrote ext data {data!r}; it is a dict with text keys")
        try:
            written = cast(dict[str, object], json.loads(json.dumps(data, allow_nan=False)))
        except (TypeError, ValueError) as exc:
            raise PluginError(f"{by} wrote ext data that is not JSON: {exc}") from exc
        stored["ext"][by] = written

    def ext(self, element: str | Edge) -> dict[str, object]:
        """A copy of the ``ext`` of a node or edge, all plugins' entries.

        Raises:
            KeyError: The node or edge does not exist.
        """
        return dict(self._stored(element)["ext"])

    def author(self, element: str | Edge) -> str:
        """The author of a node (by id) or an edge: :data:`CORE` or a plugin id.

        Only tests call this, to check who made what.

        Raises:
            KeyError: The node or edge does not exist.
        """
        return cast(str, self._stored(element)["by"])

    def node(self, node_id: str) -> Node | None:
        """The node with this id, or ``None``."""
        if not self._graph.has_node(node_id):
            return None
        return cast(Node, self._graph.nodes[node_id]["node"])

    def nodes(self, type_: str | None = None) -> tuple[Node, ...]:
        """The nodes of one type, or all of them, in the order they were added."""
        found = (cast(Node, data["node"]) for _, data in self._node_items())
        return tuple(node for node in found if type_ is None or node.type == type_)

    def edges(
        self, type_: str | None = None, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """The edges of one type, or all, with this source or target if given, in the order added.

        With a source or a target it reads that node's adjacency, so the cost is
        the node's degree and not the size of the graph.
        """
        if source is not None and self._graph.has_node(source):
            found = list(cast("Any", self._graph.out_edges(source, keys=True, data=True)))
        elif target is not None and self._graph.has_node(target):
            found = list(cast("Any", self._graph.in_edges(target, keys=True, data=True)))
        elif source is None and target is None:
            found = self._edge_items()
        else:
            return ()
        matching = [
            data for _, _, _, data in found if _matches(data["edge"], type_, source, target)
        ]
        return tuple(data["edge"] for data in sorted(matching, key=lambda data: data["seq"]))

    def copy(self) -> ExecutionGraph:
        """A graph over the same run with the same nodes and edges, to change apart from this one.

        Nodes and edges are frozen, so both graphs share them, and so the
        indexes of the run, which nothing changes after they are built. Each
        element's ``ext`` dict is copied, so a write to the copy leaves this
        graph as it was; its entries are shared, as :meth:`set_ext` replaces an
        entry whole and nothing hands out one to change.
        """
        staged = copy.copy(self)
        staged._graph = self._graph.copy()
        for _, data in staged._node_items():
            data["ext"] = dict(data["ext"])
        for _, _, _, data in staged._edge_items():
            data["ext"] = dict(data["ext"])
        return staged

    def _node_items(self) -> list[tuple[str, dict[str, Any]]]:
        """Nodes with their attributes; networkx types them too loosely to use as they are."""
        return list(cast("Any", self._graph.nodes(data=True)))

    def _edge_items(self) -> list[tuple[str, str, str, dict[str, Any]]]:
        """Edges with their keys and attributes."""
        return list(cast("Any", self._graph.edges(keys=True, data=True)))

    def _put(self, node: Node, by: str) -> None:
        self._graph.add_node(node.id, node=node, by=by, ext={})

    def _put_edge(self, edge: Edge, by: str) -> None:
        self._added += 1
        self._graph.add_edge(
            edge.source, edge.target, key=edge.type, edge=edge, by=by, ext={}, seq=self._added
        )

    def _stored(self, element: str | Edge) -> dict[str, Any]:
        """What the graph keeps of a node (by id) or an edge: the element, ``by`` and ``ext``.

        Raises:
            KeyError: The node or edge does not exist.
        """
        if isinstance(element, Edge):
            return self._graph.edges[element.source, element.target, element.type]
        return self._graph.nodes[element]

    def _written(self, element: str | Edge, by: str) -> dict[str, Any]:
        """:meth:`_stored` for a write, which refuses a missing element as a bad call.

        Raises:
            PluginError: The node or edge does not exist.
        """
        try:
            return self._stored(element)
        # TypeError: an id a plugin gave that cannot be a key; NetworkXError: a slice.
        except (KeyError, TypeError, nx.NetworkXError):
            raise PluginError(f"{by} wrote to {_named(element)}, which does not exist") from None

    def _resolves(self, fact: str) -> bool:
        """Whether a fact pointer leads to something in the run."""
        kind, _, value = fact.partition(":")
        if kind == "command":
            return value in self._commands
        if kind == "target":
            return value in self._targets
        if kind == "target_edge":
            return value.isdecimal() and int(value) < len(self._run.targets.edges)
        if kind == "test":
            return value in self._tests
        if kind == "session":
            return value in self._sessions
        return False


class GraphContext:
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
    :meth:`command` and :meth:`ext`). Nodes and edges are frozen, and what
    :meth:`ext` returns is a copy. The run is not copied (see :attr:`run`).
    """

    # Not a dataclass, and plugin_id has no setter: neither dataclasses.replace()
    # nor the public attribute makes a context that writes as another plugin.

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


def _matches(edge: Edge, type_: str | None, source: str | None, target: str | None) -> bool:
    return (
        (type_ is None or edge.type == type_)
        and (source is None or edge.source == source)
        and (target is None or edge.target == target)
    )


def _named(element: str | Edge) -> str:
    """A node or an edge as a message names it."""
    if isinstance(element, Edge):
        return f"edge {element.type} {element.source} -> {element.target}"
    return f"node {element!r}"


def _is_whole(value: object) -> bool:
    """Whether a value is an int; ``bool`` is a subclass of it but not a number here."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_tuple_of(value: object, item: type) -> bool:
    """Whether a value is a tuple whose items are all of one type."""
    items = cast("tuple[object, ...]", value) if isinstance(value, tuple) else None
    return items is not None and all(isinstance(each, item) for each in items)


def _is_path(value: object) -> bool:
    """Whether a value is a :class:`~longpole.paths.RootedPath` with a known root and a text path.

    Steps after the graph read both fields, so a RootedPath of junk would crash them.
    """
    return (
        isinstance(value, RootedPath)
        and value.root in get_args(Root)
        and isinstance(cast("object", value.path), str)
    )


def _is_reason(reason: object) -> bool:
    """Whether a value is a :class:`~longpole.graphtypes.Reason` of text and facts as text."""
    return (
        isinstance(reason, Reason)
        and isinstance(cast("object", reason.text), str)
        and _is_tuple_of(reason.facts, str)
    )


def _check_note(note: object, where: str, by: str) -> None:
    """Refuse a note that is neither text nor ``None``."""
    if note is not None and not isinstance(note, str):
        raise PluginError(f"{by} gave {where} the note {note!r}; a note is text or None")


def _check_resource(node: ResourceNode, by: str) -> None:
    """Refuse a resource without a name in its id or with a capacity no action can hold."""
    if not node.id.startswith("resource:") or node.id == "resource:":
        raise PluginError(f"{by} added resource {node.id!r}; its id is 'resource:<name>'")
    if node.capacity is not None and (not _is_whole(node.capacity) or node.capacity < 1):
        raise PluginError(
            f"{by} added resource {node.id!r} with capacity {node.capacity!r}; "
            "it is a whole number of at least 1, or None"
        )


def _check_action(action: ActionNode, by: str) -> None:
    """Refuse a field of an action with a value the model does not have.

    Commands, outputs and phases are tuples: a list a plugin kept could change
    under the steps that read them later.
    """
    # The types say all this already, but a plugin's call is not type-checked.
    if action.kind not in get_args(ActionKind):
        raise PluginError(
            f"{by} gave action {action.id!r} kind {action.kind!r}; "
            f"it is one of {get_args(ActionKind)}"
        )
    if action.session not in get_args(SessionKind):
        raise PluginError(
            f"{by} gave action {action.id!r} session {action.session!r}; "
            f"it is one of {get_args(SessionKind)}"
        )
    if not _is_tuple_of(action.commands, str):
        raise PluginError(
            f"{by} gave action {action.id!r} commands {action.commands!r}; "
            "they are a tuple of command ids"
        )
    if not _is_tuple_of(action.outputs, RootedPath) or not all(map(_is_path, action.outputs)):
        raise PluginError(
            f"{by} gave action {action.id!r} outputs {action.outputs!r}; "
            "they are a tuple of RootedPath"
        )
    if action.source is not None and not _is_path(action.source):
        raise PluginError(
            f"{by} gave action {action.id!r} source {action.source!r}; it is a RootedPath or None"
        )
    for name in ("language", "test", "config"):
        value = cast("object", getattr(action, name))
        if value is not None and not isinstance(value, str):
            raise PluginError(
                f"{by} gave action {action.id!r} {name} {value!r}; it is text or None"
            )
    if action.passed is not None and not isinstance(cast("object", action.passed), bool):
        raise PluginError(
            f"{by} gave action {action.id!r} passed {action.passed!r}; it is a bool or None"
        )
    if action.outcome not in get_args(Outcome):
        raise PluginError(
            f"{by} gave action {action.id!r} outcome {action.outcome!r}; "
            f"it is one of {get_args(Outcome)}"
        )
    if action.placement not in get_args(Placement):
        raise PluginError(
            f"{by} gave action {action.id!r} placement {action.placement!r}; "
            f"it is one of {get_args(Placement)}"
        )
    phases = cast("object", action.phases)
    if not isinstance(phases, tuple):
        raise PluginError(f"{by} gave action {action.id!r} phases {phases!r}; they are a tuple")
    for phase in cast("tuple[object, ...]", phases):
        if not isinstance(phase, ActionPhase):
            raise PluginError(
                f"{by} gave action {action.id!r} phase {phase!r}; it is an ActionPhase"
            )
        if phase.name not in get_args(PhaseName):
            raise PluginError(
                f"{by} gave action {action.id!r} phase {phase.name!r}; "
                f"it is one of {get_args(PhaseName)}"
            )
        if not _is_whole(phase.duration_ms) or phase.duration_ms < 0:
            raise PluginError(
                f"{by} gave action {action.id!r} phase {phase.name} of {phase.duration_ms!r} ms; "
                "it is a whole number of at least 0"
            )
    names = [phase.name for phase in action.phases]
    if len(set(names)) < len(names):
        raise PluginError(
            f"{by} gave action {action.id!r} phases {names}; each name may appear once"
        )
