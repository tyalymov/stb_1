"""The types of the execution graph that the core and the plugins build over a run.

The graph has actions, files and targets as nodes, and edges that say how one
led to another. Every edge records where its fact came from (measured, matched
or modeled) and why it exists. ``docs/graph.md`` describes it; the graph itself
lives in :mod:`longpole.graph`.

This module has no graph library in it, so plugins can import it cheaply.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Final, Literal

from longpole.paths import RootedPath
from longpole.run import Backtrace, Command, SessionKind

Origin = Literal["measured", "matched", "modeled"]
"""How an edge is known: read off a command, joined by CMake's facts, or derived by a rule."""

ActionKind = Literal["compile", "link", "custom", "test", "install"]

Outcome = Literal["executed", "cache_hit", "failed"]
"""How an action ended: it ran, a cache gave its outputs, or its last command exited non-zero."""

Placement = Literal["local", "remote"]
"""Where an action ran: on this machine, or on a remote executor."""

PhaseName = Literal["queued", "running", "transferring"]
"""A phase an action spent time in, as remote execution reports it."""

ReadKind = Literal["explicit", "discovered", "order_only", "tool"]
"""How an action read a file, on a ``reads`` edge:

* explicit: an input the build declares, such as the source of a compile, the
  objects of a link or the program of a test;
* discovered: an input the tool found as it ran, such as a header of a compile;
* order_only: a file the build only orders before the action;
* tool: a program the action ran to do its work, such as a code generator.
"""

WaitCause = Literal["data", "order", "resource", "session"]
"""Why an action waited for another, on a ``waited_for`` edge:

* data: it read a file the other wrote;
* order: the build ordered it after the other, as the target graph says;
* resource: both needed a resource the build had too little of;
* session: the session ran them one after another, as ``ctest`` without ``-j`` does.
"""

EDGE_ENDS: Final[Mapping[str, tuple[frozenset[str], frozenset[str]]]] = {
    "belongs_to": (frozenset({"action"}), frozenset({"target"})),
    "writes": (frozenset({"action"}), frozenset({"file"})),
    "reads": (frozenset({"file"}), frozenset({"action"})),
    "artifact_of": (frozenset({"file"}), frozenset({"target"})),
    "defined_in": (frozenset({"action", "target"}), frozenset({"file"})),
    "waited_for": (frozenset({"action"}), frozenset({"action"})),
    "uses": (frozenset({"action"}), frozenset({"resource"})),
}
"""Edge types of the core, each with the node types its source and its target may have.

A plugin's own edge types are prefixed with its id and have no such rule."""

INSTALL_ID: Final = "install"
"""Id of the install action; a run has at most one."""


@dataclass(frozen=True, kw_only=True)
class Reason:
    """Why an edge exists, in words and as pointers to facts in the run.

    Attributes:
        text: One sentence for a person.
        facts: Pointers that lead to the facts in the run: ``command:<id>``,
            ``target:<id>``, ``target_edge:<index into targets.edges>``,
            ``test:<name>``, ``session:<kind>``.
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
        note: Free text for a person; longpole never reads it.
    """

    type: ClassVar[str] = "target"

    id: str
    target: str
    note: str | None = None


@dataclass(frozen=True, kw_only=True)
class ActionPhase:
    """Time an action spent in one phase.

    Attributes:
        name: The phase.
        duration_ms: How long, in milliseconds; not negative.
    """

    name: PhaseName
    duration_ms: int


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
        outcome: How it ended; the core gives ``failed`` when its last command
            exited non-zero, ``executed`` otherwise.
        placement: Where it ran.
        phases: Time in each phase, one entry per phase name, in any order; empty
            when nothing reported them.
        note: Free text for a person; longpole never reads it.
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
    outcome: Outcome = "executed"
    placement: Placement = "local"
    phases: tuple[ActionPhase, ...] = ()
    note: str | None = None


@dataclass(frozen=True, kw_only=True)
class FileNode:
    """A file the build read or wrote.

    Attributes:
        id: ``file:<root>:<path>``.
        path: The file.
        size: Size in bytes as the last command that wrote it measured it, or
            ``None`` if no command did.
        generated: Whether the build produces it.
        note: Free text for a person; longpole never reads it.
    """

    type: ClassVar[str] = "file"

    id: str
    path: RootedPath
    size: int | None
    generated: bool
    note: str | None = None


@dataclass(frozen=True, kw_only=True)
class ResourceNode:
    """A shared capacity an action must get before it starts: a job pool, a remote executor.

    Attributes:
        id: ``resource:<name>``, see :func:`resource_id`.
        capacity: How many actions may hold it at once, or ``None`` if unknown.
        note: Free text for a person; longpole never reads it.
    """

    type: ClassVar[str] = "resource"

    id: str
    capacity: int | None = None
    note: str | None = None


@dataclass(frozen=True, kw_only=True)
class PluginNode:
    """A node of a type a plugin invented.

    Attributes:
        id: ``<type>:<anything the plugin likes>``.
        type: ``<plugin id>.<name>``.
        attrs: What the plugin knows about the node; free-form.
        note: Free text for a person; longpole never reads it.
    """

    id: str
    type: str
    attrs: dict[str, object] = field(default_factory=dict[str, object])
    note: str | None = None


Node = TargetNode | ActionNode | FileNode | ResourceNode | PluginNode


@dataclass(frozen=True, kw_only=True)
class Edge:
    """A directed relation between two nodes.

    Attributes:
        type: A core edge type, or ``<plugin id>.<name>``.
        source: Id of the node it leaves.
        target: Id of the node it enters.
        origin: How the relation is known.
        reason: Why it exists.
        kind: How the action read the file, on a ``reads`` edge; ``None`` on any other.
        cause: Why the waiter waited, on a ``waited_for`` edge; ``None`` on any other.
        note: Free text for a person; longpole never reads it.
    """

    type: str
    source: str
    target: str
    origin: Origin
    reason: Reason
    kind: ReadKind | None = None
    cause: WaitCause | None = None
    note: str | None = None


def target_node_id(fileapi_id: str) -> str:
    """Id of the node of a target, from its File API id."""
    return f"target:{fileapi_id}"


def file_node_id(path: RootedPath) -> str:
    """Id of the node of a file; the root is in it, as ``gen.c`` can be in both trees."""
    return f"file:{path.root}:{path.path}"


def resource_id(name: str) -> str:
    """Id of the node of a resource, from its name, such as a Ninja pool."""
    return f"resource:{name}"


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
