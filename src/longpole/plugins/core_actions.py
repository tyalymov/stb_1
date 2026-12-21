"""The ``core.actions`` plugin: groups a run's commands into actions.

One action is one thing the build did, however many commands it took: a
compile, a link (a static library's ``rm``, ``ar``, ``ranlib`` and ``touch`` are
one), a custom command, a test (``ctest --repeat`` is one) or the install.
Commands that only wrap others (``configure``, ``generate``, ``build``,
``cmakeBuild``, ``cmakeInstall``, ``ctest``) make no action, since a wrapper that
spans its children would outweigh every one of them on a longest path. The one exception is install:
when CMake recorded no per-script ``install`` commands, the ``cmakeInstall``
wrapper is the install action, as it is all there is.

Ids come from facts, not from order (see :mod:`longpole.graphtypes`), so the
same build gives the same ids. A compile or link also gets its
``belongs_to`` edge to its target, measured from the target name the
snippet carries.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from longpole import __version__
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
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.run import Command

ID = "core.actions"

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


class CoreActions:
    """Plugin that makes the actions of the graph out of the commands of the run.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        reads: Data types the plugin reads.
        writes: Data types the plugin writes.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ("action", "target", "belongs_to")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add one action per group of commands, and ``belongs_to`` for compiles and links."""
        warnings: list[str] = []
        ids = _ids_of_targets(ctx, warnings)
        taken: dict[str, str] = {}
        for group in _groups(ctx.run.commands, ids, warnings):
            first = group.commands[0]
            label = group.label
            action_id = label.id
            if action_id in taken:
                # The same key in a later session is not the same action; rare, so only say so.
                action_id = f"{label.id}@{first.session}"
                warnings.append(f"{label.id} is in sessions {taken[label.id]} and {first.session}")
            else:
                taken[label.id] = first.session
            ctx.add_node(_action(action_id, group))
            if label.target is not None:
                ctx.add_edge(
                    "belongs_to",
                    action_id,
                    ctx.target(label.target),
                    origin="measured",
                    reason=Reason(
                        text=f"{first.id} names target {label.target_name}",
                        facts=(f"command:{first.id}",),
                    ),
                )
        return tuple(warnings)


def _ids_of_targets(ctx: AnalyzeContext, warnings: list[str]) -> dict[str, str]:
    """File API ids by target name, for the names that are unambiguous."""
    found: dict[str, list[str]] = {}
    for target in ctx.run.targets.nodes:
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
    )


PLUGIN = CoreActions()
"""The core.actions plugin."""
