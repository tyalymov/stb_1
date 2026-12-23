"""Step 1 of the graph: group the commands into actions and tie them to their targets."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from longpole.graphtypes import (
    INSTALL_ID,
    ActionKind,
    ActionNode,
    Reason,
    compile_id,
    ctest_id,
    custom_id,
    link_id,
    unkeyed_custom_id,
)
from longpole.paths import RootedPath
from longpole.run import Command

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph

_WRAPPERS = frozenset({"configure", "generate", "build", "cmakeBuild", "ctest"})
"""Roles of commands that enclose other commands; they make no action."""


@dataclass(frozen=True, kw_only=True)
class _Label:
    """What a command is an action of."""

    id: str
    kind: ActionKind
    target_name: str | None = None
    target: str | None = None


@dataclass(frozen=True, kw_only=True)
class _Group:
    """The commands of one action, in order, before it has its final id."""

    label: _Label
    commands: tuple[Command, ...]


def add_actions(
    graph: ExecutionGraph, warnings: list[str]
) -> tuple[tuple[ActionNode, ...], dict[str, str]]:
    """Group the commands of the run into actions; tie compiles and links to their targets.

    Commands of one session with the same key make one action: a compile is
    keyed by target and source, a link by target (``rm``, ``ar``, ``ranlib``
    and ``touch`` are one link), a custom command by its outputs, a test by its
    name, and an install is one per session. Ids come from these keys, never
    from order, so two builds can be compared by them. Wrappers (``configure``,
    ``generate``, ``build``, ``cmakeBuild``, ``ctest``) make no action, since a
    wrapper spans its children and would outweigh them on a longest path. The
    exception is ``cmakeInstall``: when CMake recorded no per-script
    ``install`` commands, it is the install action.

    A compile or a link gets a measured ``belongs_to`` edge to the target its
    snippet names. A target name that several File API targets share ties no
    command and gives a warning.

    Returns:
        The actions in the order they started, and the File API id of the
        target of each compile and link that is tied to one, by action id.
    """
    ids = _ids_of_targets(graph, warnings)
    taken: dict[str, str] = {}
    made: list[ActionNode] = []
    targets: dict[str, str] = {}
    for group in _groups(graph.run.commands, ids, warnings):
        first = group.commands[0]
        label = group.label
        action_id = label.id
        if action_id in taken:
            # The same key in a later session is not the same action; rare, so only say so.
            action_id = f"{label.id}@{first.session}"
            warnings.append(f"{label.id} is in sessions {taken[label.id]} and {first.session}")
        else:
            taken[label.id] = first.session
        node = _action(action_id, group)
        graph.add_node(node)
        made.append(node)
        if label.target is not None:
            targets[action_id] = label.target
            graph.add_edge(
                "belongs_to",
                action_id,
                graph.target(label.target),
                origin="measured",
                reason=Reason(
                    text=f"{first.id} names target {label.target_name}",
                    facts=(f"command:{first.id}",),
                ),
            )
    return tuple(made), targets


def _ids_of_targets(graph: ExecutionGraph, warnings: list[str]) -> dict[str, str]:
    """File API ids by target name, for the names that are unambiguous."""
    found: dict[str, list[str]] = {}
    for target in graph.run.targets.nodes:
        if not target.imported:
            found.setdefault(target.name, []).append(target.id)
    for name, ids in found.items():
        if len(ids) > 1:
            warnings.append(f"target name {name} belongs to several targets; commands not tied")
    return {name: ids[0] for name, ids in found.items() if len(ids) == 1}


def _groups(commands: Iterable[Command], ids: dict[str, str], warnings: list[str]) -> list[_Group]:
    """Group the commands by the action they belong to, in order of first start.

    A group is a session and an id: the same key in another session is another group.
    """
    groups: dict[tuple[str, str], tuple[_Label, list[Command]]] = {}
    stand_ins: dict[tuple[str, str], tuple[_Label, list[Command]]] = {}
    for command in sorted(commands, key=lambda c: (c.start_ms, c.id)):
        label = _label(command, ids, warnings)
        if label is None:
            continue
        where = stand_ins if command.role == "cmakeInstall" else groups
        where.setdefault((command.session, label.id), (label, []))[1].append(command)
    if not any(label.kind == "install" for label, _ in groups.values()):
        groups.update(stand_ins)
    found = [_Group(label=label, commands=tuple(found)) for label, found in groups.values()]
    return sorted(found, key=lambda g: (g.commands[0].start_ms, g.commands[0].id))


def _label(command: Command, ids: dict[str, str], warnings: list[str]) -> _Label | None:
    """The action a command belongs to, or ``None`` when it makes none."""
    role = command.role
    if role in ("compile", "link"):
        name = command.target
        if name is None or (role == "compile" and command.source is None):
            warnings.append(f"{command.id}: a {role} without a target or source; no action")
            return None
        fid = ids.get(name)
        message = f"target {name} is not in the run's target graph; ids use its name"
        if fid is None and message not in warnings:
            warnings.append(message)
        key = fid or name
        if command.source is not None and role == "compile":
            return _Label(
                id=compile_id(key, command.source), kind="compile", target_name=name, target=fid
            )
        return _Label(id=link_id(key), kind="link", target_name=name, target=fid)
    if role == "custom":
        paths = tuple(dict.fromkeys(output.path for output in command.outputs))
        return _Label(
            id=custom_id(paths) if paths else unkeyed_custom_id(command.id), kind="custom"
        )
    if role == "test":
        if command.test_name is None:
            warnings.append(f"{command.id}: a test command without a test name; no action")
            return None
        return _Label(id=ctest_id(command.test_name), kind="test")
    if role in ("install", "cmakeInstall"):
        return _Label(id=INSTALL_ID, kind="install")
    if role not in _WRAPPERS:
        message = f"commands with role {role!r} make no action"
        if message not in warnings:
            warnings.append(message)
    return None


def _action(action_id: str, group: _Group) -> ActionNode:
    """The node of a group: what its commands measured."""
    commands, kind = group.commands, group.label.kind
    last = commands[-1]
    outputs: tuple[RootedPath, ...] = tuple(
        dict.fromkeys(output.path for command in commands for output in command.outputs)
    )
    return ActionNode(
        id=action_id,
        kind=kind,
        session=commands[0].session,
        commands=tuple(command.id for command in commands),
        source=commands[0].source if kind == "compile" else None,
        language=next((c.language for c in commands if c.language is not None), None),
        outputs=outputs,
        test=commands[0].test_name if kind == "test" else None,
        config=next((c.config for c in commands if c.config is not None), None),
        passed=None if kind != "test" or last.result is None else last.result == 0,
        outcome="failed" if last.result not in (0, None) else "executed",
    )
