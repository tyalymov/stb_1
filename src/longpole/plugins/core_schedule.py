"""The ``core.schedule`` plugin: what each action waited for, and why.

The actions of a run say what ran and when. They do not say what had to end
before an action could start. This plugin adds that as ``waited_for`` edges,
from the waiter to what it waited for, using the semantics of Ninja and no
limit on cores, so a longest path over them is a lower bound of the build
time. Every edge is modeled and carries a reason that leads to facts in the
run. It reads the actions and targets of ``core.graph``, the ``belongs_to``,
``reads`` and ``writes`` edges that it and other plugins added, and the target graph
of the File API in ``ctx.run``. :mod:`longpole.plugins.core_critical_path`
finds the longest chain over the edges it writes.

Example: the project of :mod:`longpole.plugins.core_graph` with a custom
command that generates version.h, built with clang. The parts that matter
here:

    src/CMakeLists.txt
        add_custom_command(OUTPUT version.h
          COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/version.h.in version.h
          DEPENDS version.h.in)
        add_library(util STATIC util.c)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
        target_include_directories(app PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
        target_link_libraries(app PRIVATE util)                  # line 9
        enable_testing()
        add_test(NAME app_runs COMMAND app)
    src/main.c
        #include "version.h"

The plugin reads the actions, each with its span: from the start of its first
command to the end of its last, in ms after ``cmake --build`` started.
``@6890...`` is the File API id of the ``src`` directory, shortened:

    action                                start   end
    compile:util::@6890...:source:util.c     23    49
    link:util::@6890...                      67   167
    custom:build:version.h                  182   191
    compile:app::@6890...:source:main.c     205   234
    link:app::@6890...                      249   286
    test:app_runs                           426   682
    install                                 798   802

and the edges that earlier plugins added:

    belongs_to   compile util.c, link util                        --> target util
                 custom version.h, compile main.c, link app,
                 test app_runs                                    --> target app
    writes       compile util.c   --> CMakeFiles/util.dir/util.c.o
                 link util        --> libutil.a
                 custom version.h --> version.h
                 compile main.c   --> CMakeFiles/app.dir/main.c.o
                 link app         --> app
    reads        util.c.o --> link util;  main.c.o --> link app;  app --> test app_runs

The target graph of ``ctx.run`` has three edges, all from line 9:
``target_edge:0`` app links util, ``target_edge:1`` app compiles with util and
``target_edge:2`` app depends on util. Nothing records that main.c includes
version.h as a ``reads`` edge.

The plugin adds six ``waited_for`` edges. Under each is the rule that gave it,
the reason text and the facts of the reason:

    link:util::@6890...  --waited_for-->  compile:util::@6890...:source:util.c
    |   file: link libutil.a reads CMakeFiles/util.dir/util.c.o, written by compile util.c
    `-- command:build:1, command:build:2

    custom:build:version.h  --waited_for-->  link:util::@6890...
    |   target: app links util (CMakeLists.txt:9 target_link_libraries);
    |   custom command version.h is a command of app
    `-- target_edge:2, target_edge:0, command:build:6

    compile:app::@6890...:source:main.c  --waited_for-->  custom:build:version.h
    |   target: compile main.c waits for custom command version.h, a command of its own target
    `-- command:build:6, target:app::@6890...

    link:app::@6890...  --waited_for-->  compile:app::@6890...:source:main.c
    |   file: link app reads CMakeFiles/app.dir/main.c.o, written by compile main.c
    `-- command:build:7, command:build:8

    link:app::@6890...  --waited_for-->  link:util::@6890...
    |   target: app links util (CMakeLists.txt:9 target_link_libraries)
    `-- target_edge:2, target_edge:0

    test:app_runs  --waited_for-->  link:app::@6890...
    |   file: test app_runs reads app, written by link app
    `-- test:app_runs, command:build:8

The compile of main.c has no edge to the link of util: Ninja orders a compile
only after the custom commands of the targets it depends on, and util has
none. It still waits for that link through version.h, which the generated
``build.ninja`` orders after ``libutil.a``. The measured times agree with
every edge, and there is no cycle, so the plugin gives no warning. The edge
of the test crosses from the test session to the build session;
``core.critical_path`` keeps only the waits inside one session.

The rules behind it, strongest reason first:

* file: an action that reads a file waits for the action that wrote it.
* target: a compile waits for the custom commands of its target and of the
  generated sources and utility commands of every target CMake orders it after;
  a link and a custom command wait for what those targets end with; a build
  event runs before or after its target's link, whichever its times say.
* session: tests that ran one after another, as ``ctest`` does without
  ``-j``, each waited for the one before.

When several rules give the same pair, the strongest wins. A wait the
measured times rule out is dropped (the rules over-approximate, and a wait
that did not happen must not sit on a critical path). A cycle, which only bad
data can make, is broken at its weakest edge. Not modeled: ``DEPENDS`` of
custom commands (the snippets give no inputs), the link of a tool that a
compile waits for under Ninja, and ``DEPENDS`` or ``FIXTURES_*`` of tests.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from itertools import pairwise
from typing import Literal

from longpole import __version__
from longpole.graphtypes import ActionNode, FileNode, Reason, TargetNode, action_span
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.plugins.core_critical_path import describe
from longpole.run import Backtrace, Command, TargetEdge

ID = "core.schedule"

_SLACK_MS = 2
"""How far a wait may overlap in the measured times before it is dropped.

CMake rounds start times to milliseconds, and a start and an end of two
commands can disagree by that much."""

_Rule = Literal["file", "target", "session"]

_RULES: tuple[_Rule, ...] = ("file", "target", "session")
"""Rules from the strongest reason to the weakest."""

_DIRECT = ("links", "orders", "compiles_with")
"""Kinds of target edge that name a call in a ``CMakeLists.txt``."""

_PHRASE = {
    "links": "links",
    "orders": "is ordered after",
    "compiles_with": "compiles with",
    "depends": "depends on",
}

_Hop = tuple[int, TargetEdge]
"""A target edge and its index in ``run.targets.edges``."""

_Labels = dict[str, str]
"""What a person calls each action: a source path, an output file, a test name.

The ids are File API hashes and paths; they stay in the facts of a reason, not in its text."""


@dataclass(frozen=True, kw_only=True)
class _Wait:
    """One candidate wait: ``waiter`` waited for ``waited``."""

    waiter: str
    waited: str
    rule: _Rule
    reason: Reason


@dataclass(frozen=True, kw_only=True)
class _Members:
    """The actions that belong to one target."""

    compiles: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    measured: tuple[str, ...] = ()
    customs: tuple[str, ...] = ()
    """Every custom action of the target, measured ones included."""

    def gating(self, *, utility: bool) -> tuple[str, ...]:
        """The custom commands a compile of this target, or of one ordered after it, waits for.

        A utility target's commands are all its work. For any other target the
        build events are left out, its own included: Ninja runs them inside the link.
        """
        if utility:
            return self.customs
        return tuple(c for c in self.customs if c not in self.measured)

    def ended(self) -> tuple[str, ...]:
        """What the target ends with: links and build events, else compiles and commands."""
        return tuple(
            dict.fromkeys([*self.links, *self.measured] or [*self.compiles, *self.customs])
        )


class CoreSchedule:
    """Plugin that models what each action waited for as ``waited_for`` edges.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ("action", "file", "target", "belongs_to", "reads", "writes")
    writes: tuple[str, ...] = ("waited_for",)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add one ``waited_for`` edge per pair of actions that the rules and the times agree on."""
        actions = {a.id: a for a in ctx.nodes("action") if isinstance(a, ActionNode)}
        commands = {c.id: c for c in ctx.run.commands}
        spans = {a.id: action_span(a, commands) for a in actions.values()}
        labels = {a.id: _label(a, commands) for a in actions.values()}
        found: dict[tuple[str, str], _Wait] = {}
        for wait in [
            *_file_waits(ctx, actions, labels),
            *_target_waits(ctx, actions, spans, labels),
            *_session_waits(actions, spans),
        ]:
            key = (wait.waiter, wait.waited)
            if key not in found or _RULES.index(wait.rule) < _RULES.index(found[key].rule):
                found[key] = wait
        warnings: list[str] = []
        kept: dict[tuple[str, str], _Wait] = {}
        dropped: dict[_Rule, int] = dict.fromkeys(_RULES, 0)
        for key, wait in found.items():
            if not _could_wait(wait.waiter, wait.waited, spans):
                dropped[wait.rule] += 1
            else:
                kept[key] = wait
        warnings.extend(
            f"{count} {rule} waits dropped: the measured times rule them out"
            for rule, count in dropped.items()
            if count
        )
        _break_cycles(kept, warnings, labels)
        for key in sorted(kept):
            ctx.add_edge("waited_for", key[0], key[1], origin="modeled", reason=kept[key].reason)
        return tuple(warnings)


def _label(action: ActionNode, commands: dict[str, Command]) -> str:
    """What an action is called in a reason: its kind and what ``describe`` names it by."""
    name = describe(action, commands)[0]
    if action.kind in ("compile", "link", "custom", "test"):
        return f"{'custom command' if action.kind == 'custom' else action.kind} {name}"
    return name


def _file_waits(
    ctx: AnalyzeContext, actions: dict[str, ActionNode], labels: _Labels
) -> list[_Wait]:
    """An action that reads a file waits for each action that wrote it.

    Any plugin may add ``reads`` and ``writes`` from a node of its own; those
    are not actions, have no span, and so no wait. An action that reads such
    a node still waits for the actions that wrote it.
    """
    files = {f.id: f for f in ctx.nodes("file") if isinstance(f, FileNode)}
    writers: dict[str, list[tuple[str, Reason]]] = {}
    for edge in ctx.edges("writes"):
        if edge.source in actions:
            writers.setdefault(edge.target, []).append((edge.source, edge.reason))
    waits: list[_Wait] = []
    for read in ctx.edges("reads"):
        if read.target not in actions:
            continue
        file = files.get(read.source)
        label = file.path.path if file is not None else read.source
        for writer, reason in writers.get(read.source, []):
            if writer == read.target:
                continue
            waits.append(
                _Wait(
                    waiter=read.target,
                    waited=writer,
                    rule="file",
                    reason=Reason(
                        text=f"{labels[read.target]} reads {label}, written by {labels[writer]}",
                        facts=tuple(dict.fromkeys((*read.reason.facts, *reason.facts))),
                        at=read.reason.at,
                    ),
                )
            )
    return waits


def _target_waits(
    ctx: AnalyzeContext,
    actions: dict[str, ActionNode],
    spans: dict[str, tuple[int, int]],
    labels: _Labels,
) -> list[_Wait]:
    """The waits that follow from the target graph, as Ninja orders them.

    Ninja puts a compile after the generated sources and utility commands of
    its own target and of every target it is ordered after, but not after build events,
    which run inside their link. A link, and a custom command of the target,
    wait for the outputs of all those targets. The ``depends`` edges are the
    build order CMake itself computed, so they decide who waits; the other
    target edges only say why.
    """
    members = _members(ctx, actions)
    if not members:
        return []
    names = {t.id: t.name for t in ctx.run.targets.nodes}
    utilities = {t.id for t in ctx.run.targets.nodes if t.type == "UTILITY"}
    indexed: list[_Hop] = list(enumerate(ctx.run.targets.edges))
    ordered_after: dict[str, list[_Hop]] = {}
    direct: dict[tuple[str, str], _Hop] = {}
    for hop in indexed:
        edge = hop[1]
        if edge.dependency is None:
            continue
        if edge.kind == "depends":
            ordered_after.setdefault(edge.target, []).append(hop)
        elif edge.kind in _DIRECT:
            direct.setdefault((edge.target, edge.dependency), hop)

    def reason(hops: list[_Hop]) -> Reason:
        return _reason(hops, names, direct)

    waits: list[_Wait] = []
    for fid, own in members.items():
        reaches = _closure(fid, ordered_after)
        for compile_ in own.compiles:
            for custom in own.gating(utility=fid in utilities):
                waits.append(
                    _custom_wait(compile_, custom, fid, [], reason, actions, names, labels)
                )
            for dep, hops in reaches.items():
                gating = members.get(dep, _Members()).gating(utility=dep in utilities)
                for custom in gating:
                    waits.append(
                        _custom_wait(compile_, custom, dep, hops, reason, actions, names, labels)
                    )
        for dep, hops in reaches.items():
            ended = members.get(dep, _Members()).ended()
            for link in own.links:
                waits.extend(_ordered_wait(link, action, hops, reason) for action in ended)
            for custom in own.customs:
                why = f"{labels[custom]} is a command of {names[fid]}"
                fact = f"command:{actions[custom].commands[0]}"
                waits.extend(
                    _ordered_wait(custom, action, hops, reason, why, fact) for action in ended
                )
        # Which side of the link a build event is on is not in the facts; the times say.
        for custom in own.measured:
            for link in own.links:
                if _could_wait(custom, link, spans):
                    waits.append(
                        _event_wait(custom, link, fid, names, actions, labels, before=False)
                    )
                elif _could_wait(link, custom, spans):
                    waits.append(
                        _event_wait(link, custom, fid, names, actions, labels, before=True)
                    )
    return waits


def _members(ctx: AnalyzeContext, actions: dict[str, ActionNode]) -> dict[str, _Members]:
    """The actions of each target, from the ``belongs_to`` edges."""
    targets = {t.id: t for t in ctx.nodes("target") if isinstance(t, TargetNode)}
    found: dict[str, dict[str, list[str]]] = {}
    for edge in ctx.edges("belongs_to"):
        action, target = actions.get(edge.source), targets.get(edge.target)
        if action is None or target is None:
            continue
        groups = found.setdefault(target.target, {})
        if action.kind == "compile":
            groups.setdefault("compiles", []).append(action.id)
        elif action.kind == "link":
            groups.setdefault("links", []).append(action.id)
        elif action.kind == "custom":
            groups.setdefault("customs", []).append(action.id)
            if edge.origin == "measured":
                groups.setdefault("measured", []).append(action.id)
    return {
        fid: _Members(**{name: tuple(ids) for name, ids in groups.items()})
        for fid, groups in found.items()
    }


def _closure(start: str, ordered_after: dict[str, list[_Hop]]) -> dict[str, list[_Hop]]:
    """Every target ``start`` is ordered after, each with the shortest chain of ``depends``."""
    paths: dict[str, list[_Hop]] = {}
    queue = deque([start])
    while queue:
        current = queue.popleft()
        for hop in ordered_after.get(current, []):
            dependency = hop[1].dependency
            if dependency is None or dependency == start or dependency in paths:
                continue
            paths[dependency] = [*paths.get(current, []), hop]
            queue.append(dependency)
    return paths


def _custom_wait(
    compile_: str,
    custom: str,
    owner: str,
    hops: list[_Hop],
    reason: Callable[[list[_Hop]], Reason],
    actions: dict[str, ActionNode],
    names: dict[str, str],
    labels: _Labels,
) -> _Wait:
    """A compile waits for a custom command of its own target or of one it is ordered after."""
    fact = f"command:{actions[custom].commands[0]}"
    if not hops:
        return _Wait(
            waiter=compile_,
            waited=custom,
            rule="target",
            reason=Reason(
                text=f"{labels[compile_]} waits for {labels[custom]}, a command of its own target",
                facts=(fact, f"target:{owner}"),
            ),
        )
    return _ordered_wait(
        compile_, custom, hops, reason, f"{labels[custom]} is a command of {names[owner]}", fact
    )


def _ordered_wait(
    waiter: str,
    waited: str,
    hops: list[_Hop],
    reason: Callable[[list[_Hop]], Reason],
    note: str | None = None,
    fact: str | None = None,
) -> _Wait:
    """A wait that CMake's build order gives; ``note`` and ``fact`` add what the chain omits."""
    why = reason(hops)
    return _Wait(
        waiter=waiter,
        waited=waited,
        rule="target",
        reason=Reason(
            text=why.text if note is None else f"{why.text}; {note}",
            facts=why.facts if fact is None else (*why.facts, fact),
            at=why.at,
        ),
    )


def _event_wait(
    waiter: str,
    waited: str,
    owner: str,
    names: dict[str, str],
    actions: dict[str, ActionNode],
    labels: _Labels,
    *,
    before: bool,
) -> _Wait:
    """A build event of a target and its link; ``before`` means the link waits for the event."""
    custom = waited if before else waiter
    side = "before" if before else "after"
    return _Wait(
        waiter=waiter,
        waited=waited,
        rule="target",
        reason=Reason(
            text=f"{labels[custom]} is a build event of {names[owner]}, run {side} its link",
            facts=(f"command:{actions[custom].commands[0]}", f"target:{owner}"),
        ),
    )


def _could_wait(waiter: str, waited: str, spans: dict[str, tuple[int, int]]) -> bool:
    """Whether the measured times allow ``waiter`` to have waited for ``waited``."""
    return spans[waited][1] - spans[waiter][0] <= _SLACK_MS


def _reason(hops: list[_Hop], names: dict[str, str], direct: dict[tuple[str, str], _Hop]) -> Reason:
    """Why the first target of a chain of edges waits for the last: the edges, and a sentence.

    The sentence names the nearest call in a ``CMakeLists.txt`` when the first
    edge is one, or when one joins the same two targets; otherwise it says
    that CMake orders them.
    """
    first_index, first = hops[0]
    last = hops[-1][1]
    assert last.dependency is not None  # only edges with a dependency are chained
    nearest = (
        (first_index, first)
        if first.kind in _DIRECT
        else direct.get((first.target, first.dependency or ""))
    )
    name = names.get(first.target, first.target)
    end = names.get(last.dependency, last.dependency)
    if len(hops) == 1 and nearest is not None:
        edge = nearest[1]
        text = f"{name} {_PHRASE[edge.kind]} {end}{_where(edge.backtrace)}"
    else:
        text = f"CMake orders {name} after {end}"
        if len(hops) > 1:
            through = ", ".join(names.get(h[1].dependency or "", "?") for h in hops[:-1])
            text += f", through {through}"
    indexes = [index for index, _ in hops] + ([nearest[0]] if nearest is not None else [])
    return Reason(
        text=text,
        facts=tuple(f"target_edge:{index}" for index in dict.fromkeys(indexes)),
        at=nearest[1].backtrace if nearest is not None else (),
    )


def _where(backtrace: Backtrace) -> str:
    """`` (CMakeLists.txt:49 target_link_libraries)`` for the innermost frame, or nothing."""
    if not backtrace or backtrace[0].line is None:
        return ""
    frame = backtrace[0]
    call = f" {frame.command}" if frame.command else ""
    return f" ({frame.file.path}:{frame.line}{call})"


def _session_waits(
    actions: dict[str, ActionNode], spans: dict[str, tuple[int, int]]
) -> list[_Wait]:
    """Tests of a session that never overlapped ran one after another; each waited for the last."""
    waits: list[_Wait] = []
    sessions: dict[str, list[ActionNode]] = {}
    for action in actions.values():
        if action.kind == "test":
            sessions.setdefault(action.session, []).append(action)
    for tests in sessions.values():
        tests.sort(key=lambda a: (spans[a.id][0], a.id))
        pairs = list(pairwise(tests))
        if not pairs or any(spans[a.id][1] - spans[b.id][0] > _SLACK_MS for a, b in pairs):
            continue
        waits.extend(
            _Wait(
                waiter=b.id,
                waited=a.id,
                rule="session",
                reason=Reason(
                    text="ctest ran the tests one after another",
                    facts=(f"command:{a.commands[0]}", f"command:{b.commands[0]}"),
                ),
            )
            for a, b in pairs
        )
    return waits


def _break_cycles(kept: dict[tuple[str, str], _Wait], warnings: list[str], labels: _Labels) -> None:
    """Drop the weakest edge of each cycle until there is none; a tie goes to the first found."""
    while True:
        sorter: TopologicalSorter[str] = TopologicalSorter()
        for waiter, waited in kept:
            sorter.add(waiter, waited)
        try:
            sorter.prepare()
            return
        except CycleError as exc:
            cycle: list[str] = exc.args[1]
        # In a CycleError each node is a predecessor, here something waited for, of the next.
        on_cycle = [(cycle[i + 1], cycle[i]) for i in range(len(cycle) - 1)]
        weakest = max(
            (key for key in on_cycle if key in kept),
            key=lambda key: _RULES.index(kept[key].rule),
        )
        del kept[weakest]
        warnings.append(
            f"{labels[weakest[0]]} waiting for {labels[weakest[1]]} dropped: it closes a cycle"
        )


PLUGIN = CoreSchedule()
"""The core.schedule plugin."""
