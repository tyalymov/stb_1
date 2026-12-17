"""The enriched run: what ``longpole enrich`` makes out of a run.

``enriched.json`` holds everything ``run.json`` holds, unchanged, and adds the
execution graph: actions, files and targets as nodes, and edges that say how
one led to another. Every edge records where its fact came from (measured,
matched or modeled), why it exists, and which plugin added it. Analyze reads
this file and nothing else. ``docs/enriched-format.md`` describes the file;
the dataclasses here mirror it, and :func:`write_enriched` and
:func:`read_enriched` are the only code that touches it.

This module has no graph library in it, so plugins and the capture callback
can import it cheaply. The graph itself is built elsewhere.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Final, Literal, cast, get_args

from longpole.errors import EnrichedFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import PluginStatus
from longpole.paths import RootedPath
from longpole.run import (
    Attachment,
    Backtrace,
    Command,
    RunHeader,
    Session,
    SessionKind,
    TargetGraph,
    TestDefinition,
    parse_backtrace,
    parse_plugin,
    parse_rooted,
    parse_run,
    parse_session_kind,
)

ENRICHED_FORMAT_VERSION: Final = 1
"""Version of the ``enriched.json`` layout in ``docs/enriched-format.md``."""

ENRICHED_FILE: Final = "enriched.json"
"""Name of the file inside ``runs/<id>/``."""

Origin = Literal["measured", "matched", "modeled"]
"""How an edge is known: read off a command, joined by CMake's facts, or derived by a rule."""

ActionKind = Literal["compile", "link", "custom", "test", "install"]

CORE_NODE_TYPES: Final = frozenset({"target", "action", "file"})
"""Node types of the core. A plugin's own types are prefixed with its id."""

CORE_EDGE_TYPES: Final = frozenset(
    {"belongs_to", "writes", "reads", "artifact_of", "defined_in", "waited_for"}
)
"""Edge types of the core. A plugin's own types are prefixed with its id."""

INSTALL_ID: Final = "install"
"""Id of the install action; a run has at most one."""


@dataclass(frozen=True, kw_only=True)
class Reason:
    """Why an edge exists, in words and as pointers into the carried run data.

    Attributes:
        text: One sentence for a person.
        facts: Pointers that lead to the facts in the run: ``command:<id>``,
            ``target:<id>``, ``target_edge:<index into targets.edges>``,
            ``test:<name>``, ``session:<kind>``, ``attachment:<id>``.
        at: Where the fact was declared (a target edge, ``add_test``), copied from
            it so a report can print the line without a lookup.
    """

    text: str
    facts: tuple[str, ...]
    at: Backtrace = ()


@dataclass(frozen=True, kw_only=True)
class TargetNode:
    """A CMake target, as a graph node.

    Attributes:
        id: ``target:<File API id>``.
        target: The File API id, a key of ``targets.nodes``.
    """

    type: ClassVar[str] = "target"

    id: str
    target: str


@dataclass(frozen=True, kw_only=True)
class ActionNode:
    """Something the build did: one or more commands that belong together.

    Attributes:
        id: See :func:`compile_id`, :func:`link_id`, :func:`custom_id`,
            :func:`ctest_id` and :data:`INSTALL_ID`.
        kind: What it was.
        session: Kind of the session its commands ran in.
        commands: Ids of its commands, in the order they ran; they are in ``commands``.
        source: Source file of a compile.
        language: Language as the snippet spells it.
        outputs: Files it produced; empty for a test and an install.
        test: Test name of a test action.
        config: Build configuration, when its commands gave one.
        passed: For a test, whether its last run exited with 0; ``None`` otherwise.
    """

    type: ClassVar[str] = "action"

    id: str
    kind: ActionKind
    session: SessionKind
    commands: tuple[str, ...]
    source: RootedPath | None
    language: str | None
    outputs: tuple[RootedPath, ...]
    test: str | None
    config: str | None
    passed: bool | None


@dataclass(frozen=True, kw_only=True)
class FileNode:
    """A file the build read or wrote.

    Attributes:
        id: ``file:<root>:<path>``.
        path: The file.
        size: Size in bytes as the last command that wrote it measured it, or
            ``None`` if no command did.
        generated: Whether the build produces it.
    """

    type: ClassVar[str] = "file"

    id: str
    path: RootedPath
    size: int | None
    generated: bool


@dataclass(frozen=True, kw_only=True)
class PluginNode:
    """A node of a type a plugin invented.

    Attributes:
        id: ``<type>:<anything the plugin likes>``.
        type: ``<plugin id>.<name>``.
        attrs: What the plugin knows about the node; free-form.
    """

    id: str
    type: str
    attrs: dict[str, object] = field(default_factory=dict[str, object])


Node = TargetNode | ActionNode | FileNode | PluginNode


@dataclass(frozen=True, kw_only=True)
class Edge:
    """A directed relation between two nodes.

    Attributes:
        type: A core edge type, or ``<plugin id>.<name>``.
        source: Id of the node it leaves.
        target: Id of the node it enters.
        origin: How the relation is known.
        reason: Why it exists.
    """

    type: str
    source: str
    target: str
    origin: Origin
    reason: Reason


@dataclass(frozen=True, kw_only=True)
class NodeEntry:
    """A node with its author and what other plugins wrote on it.

    Attributes:
        node: The node.
        by: Id of the plugin that created it.
        ext: Plugin output, one key per plugin id; a plugin writes only its own.
    """

    node: Node
    by: str
    ext: dict[str, object] = field(default_factory=dict[str, object])


@dataclass(frozen=True, kw_only=True)
class EdgeEntry:
    """An edge with its author and what other plugins wrote on it.

    Attributes:
        edge: The edge.
        by: Id of the plugin that added it.
        ext: Plugin output, one key per plugin id; a plugin writes only its own.
    """

    edge: Edge
    by: str
    ext: dict[str, object] = field(default_factory=dict[str, object])


@dataclass(frozen=True, kw_only=True)
class Graph:
    """The execution graph.

    Attributes:
        nodes: Every node.
        edges: Every edge; at most one of each ``(type, source, target)``.
    """

    nodes: tuple[NodeEntry, ...] = ()
    edges: tuple[EdgeEntry, ...] = ()


@dataclass(frozen=True, kw_only=True)
class StageLog:
    """What one stage did.

    Attributes:
        plugins: How each of its plugins ended.
        warnings: What the stage noticed and a report should show.
    """

    plugins: tuple[PluginStatus, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Enriched:
    """The whole of ``enriched.json``.

    Attributes:
        format_version: :data:`ENRICHED_FORMAT_VERSION`.
        run: Carried from ``run.json``: identity of the run.
        sessions: Carried from ``run.json``.
        targets: Carried from ``run.json``.
        tests: Carried from ``run.json``.
        commands: Carried from ``run.json``; actions point at them by id.
        attachments: Carried from ``run.json``.
        ext: Carried from ``run.json``: assemble plugins' output.
        assemble: The assemble stage's plugin statuses and warnings, carried.
        graph: What the enrich plugins built.
        plugins: How each enrich plugin ended.
        warnings: What enrich noticed and the report should show.
    """

    format_version: int = ENRICHED_FORMAT_VERSION
    run: RunHeader
    sessions: tuple[Session, ...]
    targets: TargetGraph
    tests: tuple[TestDefinition, ...]
    commands: tuple[Command, ...]
    attachments: tuple[Attachment, ...]
    ext: dict[str, object]
    assemble: StageLog
    graph: Graph
    plugins: tuple[PluginStatus, ...]
    warnings: tuple[str, ...]


def target_node_id(fileapi_id: str) -> str:
    """Id of the node of a target, from its File API id."""
    return f"target:{fileapi_id}"


def file_node_id(path: RootedPath) -> str:
    """Id of the node of a file; the root is in it, as ``gen.c`` can be in both trees."""
    return f"file:{path.root}:{path.path}"


def compile_id(target: str, source: RootedPath) -> str:
    """Id of the compile of ``source`` for a target, given as File API id (or name, if unknown)."""
    return f"compile:{target}:{source.root}:{source.path}"


def link_id(target: str) -> str:
    """Id of the link of a target, given as File API id (or name, if unknown)."""
    return f"link:{target}"


def custom_id(outputs: tuple[RootedPath, ...]) -> str:
    """Id of a custom command, from the files it produces, so it is the same on every run.

    Raises:
        ValueError: ``outputs`` is empty; use :func:`unkeyed_custom_id`.
    """
    if not outputs:
        raise ValueError("a custom command without outputs has no stable id")
    return "custom:" + ",".join(sorted(f"{path.root}:{path.path}" for path in outputs))


def unkeyed_custom_id(command_id: str) -> str:
    """Id of a custom command that produces nothing. It is not stable between runs of the build."""
    return f"custom:#{command_id}"


def ctest_id(name: str) -> str:
    """Id of the action of a test."""
    return f"test:{name}"


def action_span(action: ActionNode, commands: Mapping[str, Command]) -> tuple[int, int]:
    """Start and end of an action in milliseconds: from its earliest start to its latest end.

    Raises:
        KeyError: One of its commands is not in ``commands``.
        ValueError: The action has no commands.
    """
    if not action.commands:
        raise ValueError(f"action {action.id} has no commands")
    found = [commands[command_id] for command_id in action.commands]
    return (
        min(command.start_ms for command in found),
        max(command.start_ms + command.duration_ms for command in found),
    )


def write_enriched(directory: Path, enriched: Enriched) -> None:
    """Write ``enriched.json`` into an existing directory.

    Nodes are written sorted by id and edges by ``(type, source, target)``, so
    the same graph always gives the same file.
    """
    text = json.dumps(_document(enriched), indent=2, sort_keys=True) + "\n"
    (directory / ENRICHED_FILE).write_text(text, encoding="utf-8")


def read_enriched(directory: Path) -> Enriched:
    """Read ``enriched.json`` from a run directory.

    Raises:
        FileNotFoundError: The directory has no ``enriched.json``.
        EnrichedFormatError: The file is not JSON, has another format version, or
            has a missing field or a field of the wrong type.
    """
    path = directory / ENRICHED_FILE
    try:
        document = load_object(path)
        fields = Fields(document)
        version = fields.integer("format_version")
        if version != ENRICHED_FORMAT_VERSION:
            raise EnrichedFormatError(
                f"{path}: format version {version}, this longpole reads {ENRICHED_FORMAT_VERSION}"
            )
        assemble = fields.object("assemble")
        # The carried parts are read by the reader of run.json; it wants its own
        # plugin and warning keys, which here belong to this stage.
        carried = parse_run(Fields({**document, "plugins": [], "warnings": []}))
        graph = fields.object("graph")
        return Enriched(
            format_version=version,
            run=carried.run,
            sessions=carried.sessions,
            targets=carried.targets,
            tests=carried.tests,
            commands=carried.commands,
            attachments=carried.attachments,
            ext=carried.ext,
            assemble=StageLog(
                plugins=tuple(parse_plugin(item) for item in assemble.objects("plugins")),
                warnings=assemble.strings("warnings"),
            ),
            graph=Graph(
                nodes=tuple(_node_entry(item) for item in graph.objects("nodes")),
                edges=tuple(_edge_entry(item) for item in graph.objects("edges")),
            ),
            plugins=tuple(parse_plugin(item) for item in fields.objects("plugins")),
            warnings=fields.strings("warnings"),
        )
    except FieldError as exc:
        raise EnrichedFormatError(f"{path}: {exc}") from exc


def _document(enriched: Enriched) -> dict[str, Any]:
    """The file's content as JSON-ready data."""
    nodes = sorted(enriched.graph.nodes, key=lambda entry: entry.node.id)
    edges = sorted(
        enriched.graph.edges,
        key=lambda entry: (entry.edge.type, entry.edge.source, entry.edge.target),
    )
    return {
        "format_version": enriched.format_version,
        "run": asdict(enriched.run),
        "sessions": [asdict(item) for item in enriched.sessions],
        "targets": asdict(enriched.targets),
        "tests": [asdict(item) for item in enriched.tests],
        "commands": [asdict(item) for item in enriched.commands],
        "attachments": [asdict(item) for item in enriched.attachments],
        "ext": enriched.ext,
        "assemble": {
            "plugins": [asdict(item) for item in enriched.assemble.plugins],
            "warnings": enriched.assemble.warnings,
        },
        "graph": {
            "nodes": [_node_document(entry) for entry in nodes],
            "edges": [_edge_document(entry) for entry in edges],
        },
        "plugins": [asdict(item) for item in enriched.plugins],
        "warnings": enriched.warnings,
    }


def _node_document(entry: NodeEntry) -> dict[str, Any]:
    """A node, flat, with its type, author and ext."""
    return {
        **asdict(entry.node),
        "type": entry.node.type,
        "by": entry.by,
        "ext": entry.ext,
    }


def _edge_document(entry: EdgeEntry) -> dict[str, Any]:
    """An edge with its author and ext."""
    return {**asdict(entry.edge), "by": entry.by, "ext": entry.ext}


def _optional_rooted(fields: Fields, key: str) -> RootedPath | None:
    """A rooted path under ``key``, or ``None`` when it is absent or null.

    Raises:
        FieldError: The value is not a rooted path.
    """
    nested = fields.optional_object(key)
    return None if nested is None else parse_rooted(Fields(nested))


def _node_entry(fields: Fields) -> NodeEntry:
    """One entry of ``graph.nodes``; a type that is not a core one is a plugin's.

    Raises:
        FieldError: A field is missing or has the wrong type.
    """
    node: Node
    type_ = fields.string("type")
    if type_ == TargetNode.type:
        node = TargetNode(id=fields.string("id"), target=fields.string("target"))
    elif type_ == ActionNode.type:
        node = _action(fields)
    elif type_ == FileNode.type:
        generated = fields.optional_bool("generated")
        if generated is None:
            raise FieldError("field 'generated' must be a boolean, got None")
        node = FileNode(
            id=fields.string("id"),
            path=parse_rooted(fields.object("path")),
            size=fields.optional_int("size"),
            generated=generated,
        )
    else:
        node = PluginNode(
            id=fields.string("id"), type=type_, attrs=fields.optional_object("attrs") or {}
        )
    return NodeEntry(node=node, by=fields.string("by"), ext=fields.optional_object("ext") or {})


def _action(fields: Fields) -> ActionNode:
    """An ``action`` node.

    Raises:
        FieldError: The kind is unknown, or a field is missing or has the wrong type.
    """
    kind = fields.string("kind")
    if kind not in get_args(ActionKind):
        raise FieldError(f"field 'kind' must be one of {get_args(ActionKind)}, got {kind!r}")
    return ActionNode(
        id=fields.string("id"),
        kind=cast(ActionKind, kind),
        session=parse_session_kind(fields, "session"),
        commands=fields.strings("commands"),
        source=_optional_rooted(fields, "source"),
        language=fields.optional_string("language"),
        outputs=tuple(parse_rooted(item) for item in fields.objects("outputs")),
        test=fields.optional_string("test"),
        config=fields.optional_string("config"),
        passed=fields.optional_bool("passed"),
    )


def _edge_entry(fields: Fields) -> EdgeEntry:
    """One entry of ``graph.edges``.

    Raises:
        FieldError: The origin is unknown, or a field is missing or has the wrong type.
    """
    origin = fields.string("origin")
    if origin not in get_args(Origin):
        raise FieldError(f"field 'origin' must be one of {get_args(Origin)}, got {origin!r}")
    reason = fields.object("reason")
    return EdgeEntry(
        edge=Edge(
            type=fields.string("type"),
            source=fields.string("source"),
            target=fields.string("target"),
            origin=cast(Origin, origin),
            reason=Reason(
                text=reason.string("text"),
                facts=reason.strings("facts"),
                at=parse_backtrace(reason, "at"),
            ),
        ),
        by=fields.string("by"),
        ext=fields.optional_object("ext") or {},
    )
