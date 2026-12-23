"""The ``core.actions`` plugin: groups a run's commands into actions.

The run holds one command for each snippet CMake wrote. A person thinks in actions
instead: "compiled util.c", "linked libutil.a". One action is one thing the build
did, however many commands it took. This plugin is the first to run: it reads only
``ctx.run`` and writes the ``action`` and ``target`` nodes and the ``belongs_to``
edges that every other analyzer starts from.

Example, a project of three files::

    src/CMakeLists.txt
        cmake_minimum_required(VERSION 4.3)
        project(demo C)
        add_library(util STATIC util.c)
        add_executable(app main.c)
        target_link_libraries(app PRIVATE util)
        enable_testing()
        add_test(NAME app_runs COMMAND app)
        install(TARGETS app RUNTIME DESTINATION bin)
    src/util.c
        int util(void){return 0;}
    src/main.c
        int util(void);
        int main(void){return util();}

built and measured with::

    longpole enable build --store store
    cmake -S src -B build -G Ninja
    cmake --build build
    ctest --test-dir build
    cmake --install build --prefix inst
    longpole analyze --store store

The run that ``analyze`` loads has one command for each snippet CMake wrote::

    id           role          target  command                               ms
    configure:0  configure     -       cmake -S src -B build -G Ninja       199
    configure:1  generate      -       cmake -S src -B build -G Ninja        14
    build:0      cmakeBuild    -       cmake --build build                  155
    build:1      compile       app     cc ... -c src/main.c                  19
    build:2      compile       util    cc ... -c src/util.c                  19
    build:3      link          util    cmake -E rm -f libutil.a               6
    build:4      link          util    ar qc libutil.a util.c.o              14
    build:5      link          util    ranlib libutil.a                      11
    build:6      link          util    cmake -E touch libutil.a               6
    build:7      link          app     cc ... -o app                         29
    test:0       ctest         -       ctest --test-dir build               133
    test:1       test          -       build/app  (test app_runs)           120
    install:0    cmakeInstall  -       cmake --install build --prefix inst    4

The plugin makes six actions and two targets out of them. An action of a compile or
a link has a ``belongs_to`` edge to its target. The commands under an action are its
``commands`` field, not edges. A "from" line names the line of
``src/CMakeLists.txt`` behind the action; it is for the reader, the node does not
hold it. ``@6890...`` is the File API id of the ``src`` directory, shortened::

    compile:app::@6890...:source:main.c  --belongs_to-->  target:app::@6890...
    |   from add_executable(app main.c); output CMakeFiles/app.dir/main.c.o
    `-- build:1  cc ... -c src/main.c

    compile:util::@6890...:source:util.c  --belongs_to-->  target:util::@6890...
    |   from add_library(util STATIC util.c); output CMakeFiles/util.dir/util.c.o
    `-- build:2  cc ... -c src/util.c

    link:util::@6890...  --belongs_to-->  target:util::@6890...
    |   from add_library(util STATIC util.c); output libutil.a
    |-- build:3  cmake -E rm -f libutil.a
    |-- build:4  ar qc libutil.a util.c.o
    |-- build:5  ranlib libutil.a
    `-- build:6  cmake -E touch libutil.a

    link:app::@6890...  --belongs_to-->  target:app::@6890...
    |   from add_executable(app main.c) and target_link_libraries; output app
    `-- build:7  cc ... -o app libutil.a

    test:app_runs
    |   from add_test(NAME app_runs COMMAND app); passed
    `-- test:1  build/app

    install
    |   from install(TARGETS app ...)
    `-- install:0  cmake --install build --prefix inst

The wrappers ``configure:*``, ``build:0`` and ``test:0`` make no action. The reason
of each edge names the first command of its action, as in "build:3 names target
util".

The rules behind it:

* Wrappers make no action. ``configure``, ``generate``, ``build``, ``cmakeBuild``
  and ``ctest`` enclose other commands; a wrapper spans its children, so on a
  longest path it would outweigh every one of them. The configure session
  therefore has no actions; its time is in ``ctx.run`` for those who want it.
* Commands of one session with the same key are one action. The key of a compile
  is its target and source, of a link its target (so ``rm``, ``ar``, ``ranlib``
  and ``touch`` are one link), of a custom command its outputs, of a test its
  name (so ``ctest --repeat`` is one action), and an install is one per session.
* Ids come from those facts, never from order (see :mod:`longpole.graphtypes`),
  so the same build gives the same ids and two builds can be compared by them.
* Install: when CMake recorded per-script ``install`` commands they are the
  action. When it recorded none, as for ``cmake --install``, the ``cmakeInstall``
  wrapper is the action, as it is all there is.
* Targets: a compile or link snippet names its target, which the File API
  resolves to an id (``app::@6890...``). That gives the ``target`` node and a
  measured ``belongs_to`` edge. A name that several File API targets share ties
  no command and gives a warning.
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
