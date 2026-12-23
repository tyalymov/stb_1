"""The ``core.graph`` plugin: builds the execution graph out of the facts of the run.

It reads only ``ctx.run`` and writes the ``action``, ``target`` and ``file``
nodes and the ``belongs_to``, ``writes``, ``reads``, ``artifact_of`` and
``defined_in`` edges
that every other analyzer starts from. The work is done by steps in a fixed
order, each a plain function over the context: :func:`add_actions`,
:func:`add_custom_targets`, :func:`add_files`, :func:`add_link_inputs`,
:func:`add_test_edges`. A
step gets the actions the first step made from the step before, not by
reading the graph, so the plugin reads nothing and no other plugin can run
between the steps. The warnings of all steps go out together. A step that
raises fails the whole plugin, and the engine removes everything it added.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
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
from longpole.run import Command, TestDefinition

ID = "core.graph"


@dataclass(frozen=True, kw_only=True)
class Action:
    """An action the first step added, and the target its snippet names.

    Attributes:
        node: The action node.
        target: File API id of the target, for a compile or a link whose
            snippet names one the run knows; ``None`` otherwise.
    """

    node: ActionNode
    target: str | None


class CoreGraph:
    """Plugin that builds the graph of actions, targets and files from the run.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = (
        "action",
        "target",
        "file",
        "belongs_to",
        "writes",
        "reads",
        "artifact_of",
        "defined_in",
    )

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Run the steps in order and return the warnings of all of them."""
        warnings: list[str] = []
        actions = add_actions(ctx, warnings)
        add_custom_targets(ctx, actions, warnings)
        add_files(ctx, actions, warnings)
        add_link_inputs(ctx, actions)
        add_test_edges(ctx, actions, warnings)
        return tuple(warnings)


# Step 1: actions.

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


def add_actions(ctx: AnalyzeContext, warnings: list[str]) -> tuple[Action, ...]:
    """Group the commands of the run into actions; tie compiles and links to their targets.

    The run holds one command for each snippet CMake wrote. A person thinks in
    actions instead: "compiled util.c", "linked libutil.a". One action is one
    thing the build did, however many commands it took. Each compile and link
    gets a measured ``belongs_to`` edge to the target its snippet names.

    The rules:

    * Wrappers make no action. ``configure``, ``generate``, ``build``,
      ``cmakeBuild`` and ``ctest`` enclose other commands; a wrapper spans its
      children, so on a longest path it would outweigh every one of them. The
      configure session therefore has no actions; its time is in ``ctx.run``.
    * Commands of one session with the same key are one action. The key of a
      compile is its target and source, of a link its target (so ``rm``,
      ``ar``, ``ranlib`` and ``touch`` are one link), of a custom command its
      outputs, of a test its name (so ``ctest --repeat`` is one action), and an
      install is one per session.
    * Ids come from those facts, never from order (see
      :mod:`longpole.graphtypes`), so the same build gives the same ids and two
      builds can be compared by them.
    * Install: when CMake recorded per-script ``install`` commands they are the
      action. When it recorded none, as for ``cmake --install``, the
      ``cmakeInstall`` wrapper is the action, as it is all there is.
    * Targets: a compile or link snippet names its target, which the File API
      resolves to an id. A name that several File API targets share ties no
      command and gives a warning.
    """
    ids = _ids_of_targets(ctx, warnings)
    taken: dict[str, str] = {}
    made: list[Action] = []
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
        node = _action(action_id, group)
        ctx.add_node(node)
        made.append(Action(node=node, target=label.target))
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
    return tuple(made)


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


# Step 2: custom commands.

_RULE = ".rule"
"""Suffix of the file CMake lists as a source for the output of a custom command."""


def add_custom_targets(ctx: AnalyzeContext, actions: Sequence[Action], warnings: list[str]) -> None:
    """Add a ``belongs_to`` edge from each custom action to its targets.

    The snippet of an ``add_custom_command(OUTPUT ...)`` names no target, so the
    first step leaves its ``custom`` action untied. The analyzers that count time
    per target or schedule a target's commands need one.

    The rules:

    * Measured first. The snippet of a ``PRE_BUILD``, ``PRE_LINK`` or
      ``POST_BUILD`` command names its target. That gives one measured edge,
      and nothing is matched for that action. A name that the run lacks, or
      that several targets share, gives a warning and no edge.
    * Matched from generated sources. A command that produces a file a target
      lists as a generated source belongs to every target that lists it.
    * Matched from ``.rule`` files. A command whose output ``<path>`` has
      ``<path>.rule`` among a target's sources belongs to that target too.
      CMake lists the ``.rule`` file next to the output. For a custom target
      that has the output in ``DEPENDS`` and lists no source for the output
      itself, the ``.rule`` file is the only trace. A target that already has
      an edge from its generated source gets no second one.
    * Imported targets are skipped. A command that neither names a target nor
      makes a listed source gets no edge.
    """
    by_name: dict[str, list[str]] = {}
    listed: dict[RootedPath, list[str]] = {}
    ruled: dict[RootedPath, list[str]] = {}
    for target in ctx.run.targets.nodes:
        if target.imported:
            continue
        by_name.setdefault(target.name, []).append(target.id)
        for source in target.sources:
            if source.generated:
                listed.setdefault(source.path, []).append(target.id)
            if source.path.path.endswith(_RULE):
                output = RootedPath(root=source.path.root, path=source.path.path[: -len(_RULE)])
                ruled.setdefault(output, []).append(target.id)
    found: dict[str, None] = {}
    for action in (a.node for a in actions if a.node.kind == "custom"):
        named = next(
            (ctx.command(c) for c in action.commands if ctx.command(c).target is not None), None
        )
        if named is not None and named.target is not None:
            ids = by_name.get(named.target, [])
            if not ids:
                found[f"{named.id} names target {named.target}, which the run lacks"] = None
            elif len(ids) > 1:
                found[f"target name {named.target} belongs to several targets"] = None
            else:
                ctx.add_edge(
                    "belongs_to",
                    action.id,
                    ctx.target(ids[0]),
                    origin="measured",
                    reason=Reason(
                        text=f"{named.id} names target {named.target}",
                        facts=(f"command:{named.id}",),
                    ),
                )
            continue
        matched = dict.fromkeys(fid for output in action.outputs for fid in listed.get(output, []))
        for fid in matched:
            ctx.add_edge(
                "belongs_to",
                action.id,
                ctx.target(fid),
                origin="matched",
                reason=Reason(
                    text=f"{action.id} makes a generated source of target {fid}",
                    facts=(f"command:{action.commands[0]}", f"target:{fid}"),
                ),
            )
        by_rule: dict[str, RootedPath] = {}
        for output in action.outputs:
            for fid in ruled.get(output, []):
                if fid not in matched:
                    by_rule.setdefault(fid, output)
        for fid, output in by_rule.items():
            ctx.add_edge(
                "belongs_to",
                action.id,
                ctx.target(fid),
                origin="matched",
                reason=Reason(
                    text=(
                        f"{action.id} makes {output.path}, and target {fid} "
                        f"lists {output.path}{_RULE} as a source"
                    ),
                    facts=(f"command:{action.commands[0]}", f"target:{fid}"),
                ),
            )
    warnings.extend(found)


# Step 3: files.


def add_files(ctx: AnalyzeContext, actions: Sequence[Action], warnings: list[str]) -> None:
    """Add the files actions wrote and read and the targets' artifacts, with their edges.

    A ``file`` node is made for each file an action wrote, each source a
    compile read and each artifact the File API lists, joined to the actions
    and targets with ``writes``, ``reads`` and ``artifact_of`` edges.

    The rules:

    * Everything here is measured. An action's outputs are what its commands
      recorded as written, a compile's source is what its snippet names, and a
      target's artifacts are what the File API lists. Command lines are not
      parsed, so a header a compile includes gets no edge.
    * A ``writes`` edge names, as facts, every command of the action that wrote
      the file, as the four commands of a static library's link.
    * A link's output and the target's artifact are one node, because both name
      the same rooted path.
    * A file that two actions write gives a warning. Its size is the one the
      writer that ended last recorded.
    * Artifacts of imported targets are outside the build and get no edge.
    """
    writers: dict[RootedPath, list[str]] = {}
    for action in (a.node for a in actions):
        for output in action.outputs:
            by = tuple(
                c for c in action.commands if any(o.path == output for o in ctx.command(c).outputs)
            )
            writers.setdefault(output, []).append(action.id)
            ctx.add_edge(
                "writes",
                action.id,
                ctx.file(output),
                origin="measured",
                reason=Reason(
                    text=f"{', '.join(by)} wrote {output.path}",
                    facts=tuple(f"command:{c}" for c in by),
                ),
            )
        if action.source is not None:
            ctx.add_edge(
                "reads",
                ctx.file(action.source),
                action.id,
                origin="measured",
                reason=Reason(
                    text=f"{action.commands[0]} compiled {action.source.path}",
                    facts=(f"command:{action.commands[0]}",),
                ),
            )
    for target in ctx.run.targets.nodes:
        if target.imported:
            continue
        for artifact in target.artifacts:
            ctx.add_edge(
                "artifact_of",
                ctx.file(artifact),
                ctx.target(target.id),
                origin="measured",
                reason=Reason(
                    text=f"the File API lists {artifact.path} as an artifact of {target.name}",
                    facts=(f"target:{target.id}",),
                ),
            )
    warnings.extend(
        f"{path.root}:{path.path} is written by {', '.join(found)}"
        for path, found in writers.items()
        if len(found) > 1
    )


# Step 4: link inputs.


def add_link_inputs(ctx: AnalyzeContext, actions: Sequence[Action]) -> None:
    """Add a matched ``reads`` edge from each object a target compiled to the target's link.

    A link's snippet does not record what it read. Without these edges
    ``core.schedule`` cannot see that a link waited for its compiles. They are
    matched from facts the run already has (the target each snippet named and
    the files the compiles wrote), never from the link's command line.

    The rules:

    * Only compiles of the same target count, as the first step tied them.
    * Every output of such a compile is read by the link.
    * A library the link also reads gets no edge: it is not an object of the
      target's own compiles. ``core.schedule`` orders that link after the
      library from the File API's target dependencies instead.
    * Objects of another target, as in an ``OBJECT`` library, are not found:
      that needs the File API's object dependencies, which the run does not
      carry yet.
    """
    compiles: dict[str, list[ActionNode]] = {}
    for action in actions:
        if action.node.kind == "compile" and action.target is not None:
            compiles.setdefault(action.target, []).append(action.node)
    for link in actions:
        if link.node.kind != "link" or link.target is None:
            continue
        linked: set[str] = set()
        for compile_ in compiles.get(link.target, []):
            for output in compile_.outputs:
                file_id = ctx.file(output)
                if file_id in linked:
                    continue
                linked.add(file_id)
                ctx.add_edge(
                    "reads",
                    file_id,
                    link.node.id,
                    origin="matched",
                    reason=Reason(
                        text=f"{link.node.id} links the objects its target's compiles wrote",
                        facts=(
                            f"command:{compile_.commands[0]}",
                            f"command:{link.node.commands[0]}",
                        ),
                    ),
                )


# Step 5: tests.


def add_test_edges(ctx: AnalyzeContext, actions: Sequence[Action], warnings: list[str]) -> None:
    """Tie each test action to its ``add_test`` line and to the target whose program it runs.

    The first step makes one ``test`` action per test that ran, tied to
    nothing. These edges let the critical path of a test session name the
    target, and let ``core.schedule`` see that the test waited for the link of
    its program. They come from the test listing in ``ctx.run``, what
    ``ctest --show-only=json-v1`` prints.

    The rules:

    * ``defined_in`` is measured: CMake records the ``add_test`` call.
    * A test belongs to a target, and reads its file, when its program is the
      artifact of a target; that is a match. A test that runs a script or a
      system tool gets neither edge. Command lines are not looked at:
      ``program`` is what the listing says ``argv[0]`` is.
    * A test that ran but is not in the listing gives a warning and no edge.
    """
    definitions: dict[str, TestDefinition] = {}
    for definition in ctx.run.tests:
        definitions.setdefault(definition.name, definition)
    owners: dict[RootedPath, list[str]] = {}
    for node in ctx.run.targets.nodes:
        if not node.imported:
            for artifact in node.artifacts:
                owners.setdefault(artifact, []).append(node.id)
    for action in (a.node for a in actions):
        if action.kind != "test" or action.test is None:
            continue
        definition = definitions.get(action.test)
        if definition is None:
            warnings.append(f"test {action.test} ran but is not in the test listing")
            continue
        fact = f"test:{definition.name}"
        if definition.defined_at:
            frame = definition.defined_at[0]
            ctx.add_edge(
                "defined_in",
                action.id,
                ctx.file(frame.file),
                origin="measured",
                reason=Reason(
                    text=f"the test listing puts add_test at {frame.file.path}:{frame.line}",
                    facts=(fact,),
                    at=(frame,),
                ),
            )
        program = definition.program
        if program is None or program not in owners:
            continue
        ctx.add_edge(
            "reads",
            ctx.file(program),
            action.id,
            origin="matched",
            reason=Reason(
                text=f"test {definition.name} runs {program.path}",
                facts=(fact,),
                at=definition.defined_at[:1],
            ),
        )
        for fid in owners[program]:
            ctx.add_edge(
                "belongs_to",
                action.id,
                ctx.target(fid),
                origin="matched",
                reason=Reason(
                    text=f"test {definition.name} runs {program.path}, an artifact of {fid}",
                    facts=(fact, f"target:{fid}"),
                    at=definition.defined_at[:1],
                ),
            )


PLUGIN = CoreGraph()
"""The core.graph plugin."""
