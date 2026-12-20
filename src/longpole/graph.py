"""The execution graph enrich plugins build, kept apart from the capture path.

:class:`ExecutionGraph` stores nodes and edges in a ``networkx`` multigraph and
enforces the rules of ``docs/enriched-format.md`` as plugins add to it: ids and
types are the plugin's own, every edge has an origin and a reason that leads to
a fact in the run, and each element remembers its author and the ``ext`` of
every plugin. Plugins do not touch it directly; they get an
:class:`~longpole.plugins.api.EnrichContext`, or, once the graph is built and
loaded back from ``enriched.json``, a read-only
:class:`~longpole.plugins.api.AnalyzeContext`. Only ``longpole.enrich`` and
``longpole.analyze`` import this module, so ``networkx`` stays out of every
build's import path.
"""

from __future__ import annotations

import json
from typing import Any, cast, get_args

import networkx as nx

from longpole.enriched import (
    CORE_EDGE_TYPES,
    ActionNode,
    Edge,
    EdgeEntry,
    Enriched,
    FileNode,
    Graph,
    Node,
    NodeEntry,
    Origin,
    PluginNode,
    Reason,
    TargetNode,
    file_node_id,
    target_node_id,
)
from longpole.errors import PluginError
from longpole.paths import RootedPath
from longpole.run import Command, Run

_EdgeKey = tuple[str, str, str]


class ExecutionGraph:
    """Nodes and edges of one enrich pass, with the run they are about.

    Each node and edge is stored with its author (``by``) and its ``ext``,
    one entry per plugin. Methods take the id of the plugin that acts, so the
    context can fix it and a plugin cannot write as another.
    """

    def __init__(self, run: Run) -> None:
        """Index the run: what a fact may point at, and what is known about files."""
        self._run = run
        self._graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
        self._edge_ext: dict[_EdgeKey, dict[str, object]] = {}
        self._added = 0
        self._commands = {command.id: command for command in run.commands}
        self._targets = {target.id for target in run.targets.nodes}
        self._tests = {test.name for test in run.tests}
        self._sessions = {session.kind for session in run.sessions}
        self._attachments = {attachment.id for attachment in run.attachments}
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

    @classmethod
    def load(cls, enriched: Enriched) -> ExecutionGraph:
        """The graph an enrich pass left, read back from its file for analysis.

        Nodes and edges keep their author, ``ext`` and order. They were checked
        when they were added, so they are not checked again; analyze only reads.
        """
        run = Run(
            run=enriched.run,
            sessions=enriched.sessions,
            targets=enriched.targets,
            tests=enriched.tests,
            commands=enriched.commands,
            attachments=enriched.attachments,
            ext=enriched.ext,
            plugins=enriched.assemble.plugins,
            warnings=enriched.assemble.warnings,
        )
        graph = cls(run)
        for node_entry in enriched.graph.nodes:
            graph._put(node_entry.node, node_entry.by, dict(node_entry.ext))
        for edge_entry in enriched.graph.edges:
            graph._put_edge(edge_entry.edge, edge_entry.by, dict(edge_entry.ext))
        return graph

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

    def add_node(self, plugin_id: str, node: ActionNode | PluginNode) -> None:
        """Add an action, or a node of the plugin's own type.

        Raises:
            PluginError: The id is taken; a plugin node's type is not
                ``<plugin id>.<name>`` or its id does not start with ``<type>:``; an
                action's id does not start with its kind or names an unknown command.
        """
        if self._graph.has_node(node.id):
            raise PluginError(f"plugin {plugin_id} added node {node.id!r}, which already exists")
        if isinstance(node, PluginNode):
            if not node.type.startswith(f"{plugin_id}."):
                raise PluginError(
                    f"plugin {plugin_id} added a node of type {node.type!r}; "
                    f"its own types start with '{plugin_id}.'"
                )
            if not node.id.startswith(f"{node.type}:"):
                raise PluginError(f"node id {node.id!r} must start with '{node.type}:'")
        else:
            if node.id != node.kind and not node.id.startswith(f"{node.kind}:"):
                raise PluginError(f"action id {node.id!r} must start with its kind {node.kind!r}")
            unknown = [c for c in node.commands if c not in self._commands]
            if unknown:
                raise PluginError(f"action {node.id!r} names unknown commands {unknown}")
        self._put(node, plugin_id)

    def file(self, plugin_id: str, path: RootedPath) -> str:
        """The id of the file's node, creating it from what the run knows of the file."""
        node_id = file_node_id(path)
        if not self._graph.has_node(node_id):
            self._put(
                FileNode(
                    id=node_id,
                    path=path,
                    size=self._sizes.get(path),
                    generated=path in self._generated,
                ),
                plugin_id,
            )
        return node_id

    def target(self, plugin_id: str, fileapi_id: str) -> str:
        """The id of the target's node, creating it.

        Raises:
            ValueError: The run has no target with that File API id.
        """
        if fileapi_id not in self._targets:
            raise ValueError(f"unknown target {fileapi_id!r}")
        node_id = target_node_id(fileapi_id)
        if not self._graph.has_node(node_id):
            self._put(TargetNode(id=node_id, target=fileapi_id), plugin_id)
        return node_id

    def add_edge(
        self,
        plugin_id: str,
        type_: str,
        source: str,
        target: str,
        *,
        origin: Origin,
        reason: Reason,
    ) -> Edge:
        """Add an edge; core types are open to every plugin, its own are ``<plugin id>.<name>``.

        Raises:
            PluginError: An end is not a node; the type is neither core nor the
                plugin's own; the origin is unknown; the reason has no facts, or a
                fact does not lead anywhere in the run; the edge already exists.
        """
        for end in (source, target):
            if not self._graph.has_node(end):
                raise PluginError(f"plugin {plugin_id} added an edge to unknown node {end!r}")
        if type_ not in CORE_EDGE_TYPES and not type_.startswith(f"{plugin_id}."):
            raise PluginError(
                f"plugin {plugin_id} added an edge of type {type_!r}; "
                f"its own types start with '{plugin_id}.'"
            )
        if origin not in get_args(Origin):
            raise PluginError(f"edge origin {origin!r} is not one of {get_args(Origin)}")
        if not reason.facts:
            raise PluginError(f"edge {type_} {source} -> {target} has no facts in its reason")
        for fact in reason.facts:
            if not self._resolves(fact):
                raise PluginError(
                    f"edge {type_} {source} -> {target}: fact {fact!r} is not in the run"
                )
        if self._graph.has_edge(source, target, key=type_):
            raise PluginError(f"plugin {plugin_id} added edge {type_} {source} -> {target} twice")
        edge = Edge(type=type_, source=source, target=target, origin=origin, reason=reason)
        self._put_edge(edge, plugin_id, {})
        return edge

    def set_ext(self, plugin_id: str, element: str | Edge, data: dict[str, object]) -> None:
        """Replace the plugin's entry in the ``ext`` of a node (by id) or an edge.

        The data is copied through JSON, so what cannot be written is refused here.

        Raises:
            KeyError: The node or edge does not exist.
            ValueError: ``data`` cannot be written as JSON.
        """
        try:
            copy = cast(dict[str, object], json.loads(json.dumps(data)))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"ext data of plugin {plugin_id} is not JSON: {exc}") from exc
        self._ext_of(element)[plugin_id] = copy

    def ext(self, element: str | Edge) -> dict[str, object]:
        """A copy of the ``ext`` of a node or edge, all plugins' entries.

        Raises:
            KeyError: The node or edge does not exist.
        """
        return dict(self._ext_of(element))

    def node(self, node_id: str) -> Node | None:
        """The node with this id, or ``None``."""
        if not self._graph.has_node(node_id):
            return None
        return cast(Node, self._graph.nodes[node_id]["node"])

    def nodes(self, type_: str | None = None) -> tuple[Node, ...]:
        """Every node, or those of one type, in the order they were added."""
        found = (cast(Node, data["node"]) for _, data in self._node_items())
        return tuple(node for node in found if type_ is None or node.type == type_)

    def edges(
        self, type_: str | None = None, *, source: str | None = None, target: str | None = None
    ) -> tuple[Edge, ...]:
        """Every edge that matches the given type, source and target, in the order added.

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

    def discard(self, plugin_id: str) -> None:
        """Remove everything the plugin added or wrote: its edges, then its nodes, then its ext.

        The engine calls this as soon as a plugin fails, so nothing later hangs
        on what is removed. A shared ``file`` or ``target`` node the plugin
        created goes with it; a later plugin that asks for it again gets a new
        node with itself as author. Nodes made by earlier plugins stay.
        """
        for source, target, key, data in self._edge_items():
            if data["by"] == plugin_id:
                self._graph.remove_edge(source, target, key)
                del self._edge_ext[(key, source, target)]
        for node_id, data in self._node_items():
            if data["by"] == plugin_id:
                self._graph.remove_node(node_id)
        for _, data in self._node_items():
            data["ext"].pop(plugin_id, None)
        for ext in self._edge_ext.values():
            ext.pop(plugin_id, None)

    def freeze(self) -> Graph:
        """The graph as the model of ``enriched.json``, nodes by id and edges by key."""
        nodes = tuple(
            NodeEntry(node=data["node"], by=data["by"], ext=dict(data["ext"]))
            for _, data in sorted(self._node_items(), key=lambda item: item[0])
        )
        edges = tuple(
            sorted(
                (
                    EdgeEntry(
                        edge=data["edge"],
                        by=data["by"],
                        ext=dict(self._edge_ext[(key, source, target)]),
                    )
                    for source, target, key, data in self._edge_items()
                ),
                key=lambda e: (e.edge.type, e.edge.source, e.edge.target),
            )
        )
        return Graph(nodes=nodes, edges=edges)

    def _node_items(self) -> list[tuple[str, dict[str, Any]]]:
        """Nodes with their attributes; networkx types them too loosely to use as they are."""
        return list(cast("Any", self._graph.nodes(data=True)))

    def _edge_items(self) -> list[tuple[str, str, str, dict[str, Any]]]:
        """Edges with their keys and attributes."""
        return list(cast("Any", self._graph.edges(keys=True, data=True)))

    def _put(self, node: Node, plugin_id: str, ext: dict[str, object] | None = None) -> None:
        self._graph.add_node(node.id, node=node, by=plugin_id, ext={} if ext is None else ext)

    def _put_edge(self, edge: Edge, plugin_id: str, ext: dict[str, object]) -> None:
        self._added += 1
        self._graph.add_edge(
            edge.source, edge.target, key=edge.type, edge=edge, by=plugin_id, seq=self._added
        )
        self._edge_ext[(edge.type, edge.source, edge.target)] = ext

    def _ext_of(self, element: str | Edge) -> dict[str, object]:
        if isinstance(element, Edge):
            return self._edge_ext[(element.type, element.source, element.target)]
        return cast(dict[str, object], self._graph.nodes[element]["ext"])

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
        if kind == "attachment":
            return value in self._attachments
        return False


def _matches(
    edge: Edge, type_: str | None, source: str | None = None, target: str | None = None
) -> bool:
    return (
        (type_ is None or edge.type == type_)
        and (source is None or edge.source == source)
        and (target is None or edge.target == target)
    )
