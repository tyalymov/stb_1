"""The schedule: what each action waited for, and why.

The actions of a run say what ran and when. They do not say what had to end
before an action could start. :func:`add_waits` adds that as ``waited_for``
edges, from the waiter to what it waited for, using the semantics of Ninja and
no limit on cores, so a longest path over them is a lower bound of the build
time. It runs last, after :func:`longpole.core.build` and the plugins, because
it reads their ``belongs_to``, ``reads`` and ``writes`` edges, together with
the target facts and target edges of the File API.

Each action is measured by its span, from the start of its first command to
the end of its last. These rules propose waits, strongest reason first:

- file: an action that reads a file waits for the action that wrote it;
- target, in four parts: a compile waits for the custom commands of its own
  target that are not build events, since Ninja runs those inside the link;
  a compile also waits for the generated sources and utility commands of
  every target CMake orders its target after; a link and a custom command
  wait for what those targets end with; a build event runs before or after
  its target's link, whichever its times say;
- session: tests that ran one after another, as ``ctest`` does without
  ``-j``, each waited for the one before.

When several rules give the same pair, the strongest wins, and it gives the
cause in ``edge_waits``: file gives ``data``, target ``order``, session
``session``. A wait that the measured times rule out is dropped, since the
rules over-approximate and a wait that did not happen must not sit on a longest
path. A cycle, which only bad data can make, is broken at its weakest edge.
Both leave a warning with source ``schedule``. Not modeled: ``DEPENDS`` of
custom commands (the snippets give no inputs), the link of a tool that a
compile waits for under Ninja, and ``DEPENDS`` or ``FIXTURES_*`` of tests.

Example, a build of this project with clang, where ``target_edges`` 1 to 3
are app links util, app compiles with util and app depends on util, all from
line 9:

    add_custom_command(OUTPUT version.h COMMAND ... DEPENDS version.h.in)
    add_library(util STATIC util.c)
    add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
    target_link_libraries(app PRIVATE util)                  # line 9
    add_test(NAME app_runs COMMAND app)

The custom command ran from 847 to 854 ms after the build started, the link
of util from 51 to 835 and the compile of main.c from 864 to 899. Of the six
waits it adds, written in the order of their keys, the first two are:

    add_waits(conn)
    database.read(conn, "SELECT s.key, t.key, w.cause, e.reason_text FROM edges e"
                        " JOIN edge_waits w ON w.edge_id = e.id"
                        " JOIN nodes s ON s.id = e.source_id JOIN nodes t ON t.id = e.target_id"
                        " ORDER BY e.id")
    # rows=[("compile:app::@6890...:source:main.c", "custom:build:version.h", "order",
    #        "compile main.c waits for custom command version.h, a command of its own target"),
    #       ("custom:build:version.h", "link:util::@6890...", "order",
    #        "app links util (CMakeLists.txt:9 target_link_libraries);"
    #        " custom command version.h is a command of app"),
    #       ...]

The second has the facts ``target_edges`` 3 and 1 and the custom command's
first command, and its ``reason_backtrace_id`` is the backtrace of the
target_link_libraries call. Nothing in the core records that main.c includes
version.h, so the compile waits by the target rule; the ``clang`` plugin can
add that read as ``discovered``, and then the file rule gives ``data``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from itertools import pairwise
from typing import Final, Literal

from longpole import database
from longpole.core.actions import first_commands
from longpole.core.edges import FACT_COLUMNS, insert_edge_facts
from longpole.database import Connection

_SLACK_MS: Final = 2
"""How far a wait may overlap in the measured times before it is dropped.

CMake rounds start times to milliseconds, and a start and an end of two
commands can disagree by that much."""

_Rule = Literal["file", "target", "session"]

_CAUSES: Final[dict[_Rule, str]] = {"file": "data", "target": "order", "session": "session"}
"""The wait cause each rule gives, strongest rule first."""

_PHRASE: Final = {
    "links": "links",
    "orders": "is ordered after",
    "compiles_with": "compiles with",
}

_Fact = tuple[str, int]
"""A fact as its type and the id of its row, such as ``("command", 4)``."""


@dataclass(frozen=True, kw_only=True)
class _Action:
    """An action node with what the rules read of it."""

    key: str
    kind: str
    session_id: int
    first_command: int
    start_ms: int
    end_ms: int
    label: str
    """What a person calls it in a reason, such as ``compile main.c``."""


@dataclass(frozen=True, kw_only=True)
class _Edge:
    """An edge of the graph the rules read, its ends as node ids, with its facts in order."""

    source: int
    target: int
    origin: str
    facts: tuple[_Fact, ...]
    backtrace: int | None


@dataclass(frozen=True, kw_only=True)
class _TargetEdge:
    """A row of ``target_edges``, its ends as target fact ids.

    ``where`` is `` (<file>:<line> <command>)`` or empty.
    """

    id: int
    kind: str
    dependent: int
    dependency: int | None
    backtrace: int | None
    where: str


@dataclass(frozen=True, kw_only=True)
class _Reason:
    """Why a wait holds: a sentence, its facts, and the backtrace of its nearest declaration."""

    text: str
    facts: tuple[_Fact, ...]
    backtrace: int | None = None


@dataclass(frozen=True, kw_only=True)
class _Wait:
    """One candidate wait: ``waiter`` waited for ``waited``, both action node ids."""

    waiter: int
    waited: int
    rule: _Rule
    reason: _Reason


@dataclass(kw_only=True)
class _Members:
    """The actions that belong to one target."""

    compiles: list[int] = field(default_factory=list[int])
    links: list[int] = field(default_factory=list[int])
    build_events: list[int] = field(default_factory=list[int])
    """The custom actions that name the target, as only build events do."""
    customs: list[int] = field(default_factory=list[int])
    """Every custom action of the target, build events included."""

    def gating(self, *, utility: bool) -> list[int]:
        """The custom commands a compile of this target, or of one ordered after it, waits for.

        A utility target's commands are all its work. For any other target the
        build events are left out, its own included: Ninja runs them inside the link.
        """
        if utility:
            return self.customs
        return [c for c in self.customs if c not in self.build_events]

    def ended(self) -> list[int]:
        """What the target ends with: links and build events, else compiles and commands."""
        return list(
            dict.fromkeys([*self.links, *self.build_events] or [*self.compiles, *self.customs])
        )


@dataclass(frozen=True, kw_only=True)
class _Targets:
    """What the target rule reads of the targets, each by its ``target_facts`` id."""

    names: dict[int, str]
    utilities: frozenset[int]
    fact_of_node: dict[int, int]
    """The target fact of each target node."""
    edges: list[_TargetEdge]


def add_waits(conn: Connection) -> None:
    """Write one ``waited_for`` edge per pair of actions that the rules and the times agree on.

    It runs after the core and the plugins, in one transaction of its own.
    """
    with database.transaction(conn):
        actions = _actions(conn)
        edges = _edges(conn)
        found: dict[tuple[int, int], _Wait] = {}
        # Strongest rule first, so the first reason of a pair stays.
        for wait in [
            *_file_waits(conn, edges, actions),
            *_target_waits(_targets(conn), edges.get("belongs_to", []), actions),
            *_session_waits(actions),
        ]:
            # A custom command of two targets meets itself when one depends on the other.
            if wait.waiter != wait.waited:
                found.setdefault((wait.waiter, wait.waited), wait)
        kept = {key: w for key, w in found.items() if _could_wait(actions, w.waiter, w.waited)}
        dropped = [w.rule for key, w in found.items() if key not in kept]
        warnings = [
            f"{dropped.count(rule)} {rule} waits dropped: the measured times rule them out"
            for rule in _CAUSES
            if rule in dropped
        ]
        warnings += _break_cycles(kept, actions)
        _write(conn, kept, actions, warnings)


def _actions(conn: Connection) -> dict[int, _Action]:
    """Every action that has commands, by node id, with its span and label."""
    outputs: dict[int, dict[int, str]] = {}
    for action_id, path_id, path in conn.execute(
        "SELECT c.action_id, p.id, p.path FROM commands c"
        " JOIN command_outputs o ON o.command_id = c.id JOIN paths p ON p.id = o.path_id"
        " WHERE c.action_id IS NOT NULL ORDER BY c.action_id, c.start_ms, c.id, o.position"
    ):
        outputs.setdefault(action_id, {}).setdefault(path_id, path)
    rows = conn.execute(
        "SELECT n.id, n.key, a.kind, a.session_id, f.id, f.command_line, sp.path, f.target_name,"
        " f.test_name, s.start_ms, s.end_ms"
        " FROM actions a JOIN nodes n ON n.id = a.node_id"
        " JOIN (SELECT action_id, MIN(start_ms) AS start_ms,"
        "  MAX(start_ms + duration_ms) AS end_ms FROM commands GROUP BY action_id) s"
        "  ON s.action_id = a.node_id"
        f" JOIN ({first_commands()}) f ON f.action_id = a.node_id"
        " LEFT JOIN paths sp ON sp.id = f.source_path_id ORDER BY n.id"
    )
    return {
        node_id: _Action(
            key=key,
            kind=kind,
            session_id=session_id,
            first_command=first,
            start_ms=start_ms,
            end_ms=end_ms,
            label=_label(
                kind,
                source=source,
                target=target,
                test=test,
                outputs=list(outputs.get(node_id, {}).values()),
                command_line=command_line,
            ),
        )
        for (
            node_id,
            key,
            kind,
            session_id,
            first,
            command_line,
            source,
            target,
            test,
            start_ms,
            end_ms,
        ) in rows
    }


def _label(
    kind: str,
    *,
    source: str | None,
    target: str | None,
    test: str | None,
    outputs: list[str],
    command_line: str | None,
) -> str:
    """What an action is called in a reason, such as ``compile main.c``.

    A compile, link, custom command or test gets its kind before the name:
    its source, test name, outputs or command line. A link without outputs is
    named by its target. Another action is its outputs, or else its kind.
    """
    if kind == "compile" and source is not None:
        name = source
    elif kind == "test" and test is not None:
        name = test
    elif outputs:
        name = ", ".join(outputs)
    elif kind == "link" and target is not None:
        name = target
    elif kind == "custom":
        name = command_line or "(custom command)"
    else:
        name = kind
    if kind in ("compile", "link", "custom", "test"):
        return f"{'custom command' if kind == 'custom' else kind} {name}"
    return name


def _edges(conn: Connection) -> dict[str, list[_Edge]]:
    """The ``reads``, ``writes`` and ``belongs_to`` edges by type, by the keys of their ends.

    Their order decides the order of the members of a target, which of two
    reasons for one wait is kept, and where a cycle is broken on a tie; keys,
    unlike edge ids, do not depend on how a step or a plugin wrote the edges.
    """
    # The schema sets exactly one of the columns, so their order does not matter.
    fact_id = ", ".join(f"f.{column}" for column in FACT_COLUMNS.values())
    facts: dict[int, list[_Fact]] = {}
    for edge_id, fact_type, row in conn.execute(
        f"SELECT f.edge_id, f.fact_type, COALESCE({fact_id})"
        " FROM edge_facts f JOIN edges e ON e.id = f.edge_id"
        " WHERE e.type IN ('reads', 'writes', 'belongs_to') ORDER BY f.edge_id, f.position"
    ):
        facts.setdefault(edge_id, []).append((fact_type, row))
    found: dict[str, list[_Edge]] = {}
    for edge_id, type_, source, target, origin, backtrace in conn.execute(
        "SELECT e.id, e.type, e.source_id, e.target_id, e.origin, e.reason_backtrace_id"
        " FROM edges e JOIN nodes s ON s.id = e.source_id JOIN nodes t ON t.id = e.target_id"
        " WHERE e.type IN ('reads', 'writes', 'belongs_to') ORDER BY s.key, t.key"
    ):
        found.setdefault(type_, []).append(
            _Edge(
                source=source,
                target=target,
                origin=origin,
                facts=tuple(facts.get(edge_id, ())),
                backtrace=backtrace,
            )
        )
    return found


def _file_waits(
    conn: Connection, edges: dict[str, list[_Edge]], actions: dict[int, _Action]
) -> list[_Wait]:
    """An action that reads a file waits for each action that wrote it."""
    paths: dict[int, str] = dict(
        conn.execute("SELECT f.node_id, p.path FROM files f JOIN paths p ON p.id = f.path_id")
    )
    writers: dict[int, list[_Edge]] = {}
    for write in edges.get("writes", []):
        writers.setdefault(write.target, []).append(write)
    waits: list[_Wait] = []
    for read in edges.get("reads", []):
        reader = actions[read.target].label
        for write in writers.get(read.source, []):
            text = f"{reader} reads {paths[read.source]}, written by {actions[write.source].label}"
            waits.append(
                _Wait(
                    waiter=read.target,
                    waited=write.source,
                    rule="file",
                    reason=_Reason(
                        text=text,
                        facts=tuple(dict.fromkeys((*read.facts, *write.facts))),
                        backtrace=read.backtrace,
                    ),
                )
            )
    return waits


def _targets(conn: Connection) -> _Targets:
    """The targets with their nodes, and their edges with the innermost frame of each."""
    names: dict[int, str] = {}
    utilities: set[int] = set()
    for fact_id, name, type_ in conn.execute("SELECT id, name, type FROM target_facts"):
        names[fact_id] = name
        if type_ == "UTILITY":
            utilities.add(fact_id)
    edges = [
        _TargetEdge(
            id=edge_id,
            kind=kind,
            dependent=dependent,
            dependency=dependency,
            backtrace=backtrace,
            where="" if line is None else f" ({path}:{line}{f' {call}' if call else ''})",
        )
        for edge_id, kind, dependent, dependency, backtrace, path, line, call in conn.execute(
            "SELECT e.id, e.kind, e.target_fact_id, e.dependency_fact_id, e.backtrace_id,"
            " p.path, f.line, f.command FROM target_edges e"
            " LEFT JOIN frames f ON f.backtrace_id = e.backtrace_id AND f.position = 0"
            " LEFT JOIN paths p ON p.id = f.path_id ORDER BY e.id"
        )
    ]
    return _Targets(
        names=names,
        utilities=frozenset(utilities),
        fact_of_node=dict(conn.execute("SELECT node_id, target_fact_id FROM targets")),
        edges=edges,
    )


def _target_waits(
    targets: _Targets, belongs_to: list[_Edge], actions: dict[int, _Action]
) -> list[_Wait]:
    """The waits that follow from the target graph, as Ninja orders them, target by target.

    The ``depends`` edges are the build order CMake itself computed, so they
    decide who waits; the other target edges only say why.
    """
    rule = _TargetRule(
        targets=targets, members=_members(targets, belongs_to, actions), actions=actions
    )
    ordered_after: dict[int, list[_TargetEdge]] = {}
    direct: dict[tuple[int, int], _TargetEdge] = {}
    for edge in targets.edges:
        if edge.dependency is None:
            continue
        if edge.kind == "depends":
            ordered_after.setdefault(edge.dependent, []).append(edge)
        else:
            direct.setdefault((edge.dependent, edge.dependency), edge)
    waits: list[_Wait] = []
    for owner in rule.members:
        after = {
            dependency: _reason(hops, targets.names, direct)
            for dependency, hops in _closure(owner, ordered_after).items()
        }
        waits += rule.own_commands(owner)
        waits += rule.ordered_commands(owner, after)
        waits += rule.ordered_ends(owner, after)
        waits += rule.build_events(owner)
    return waits


@dataclass(frozen=True, kw_only=True)
class _TargetRule:
    """The parts of the target rule, one method each, in the order the module lists them.

    ``owner`` is the target fact whose actions wait; ``after`` holds each target
    it is ordered after, with why.
    """

    targets: _Targets
    members: dict[int, _Members]
    actions: dict[int, _Action]

    def own_commands(self, owner: int) -> list[_Wait]:
        """A compile waits for the custom commands of its own target that are not build events."""
        own = self.members[owner]
        waits: list[_Wait] = []
        for compile_ in own.compiles:
            for custom in self._gating(owner):
                label = self.actions[compile_].label
                text = (
                    f"{label} waits for {self.actions[custom].label}, a command of its own target"
                )
                facts = (("command", self.actions[custom].first_command), ("target", owner))
                waits.append(
                    _Wait(
                        waiter=compile_,
                        waited=custom,
                        rule="target",
                        reason=_Reason(text=text, facts=facts),
                    )
                )
        return waits

    def ordered_commands(self, owner: int, after: dict[int, _Reason]) -> list[_Wait]:
        """A compile waits for the generated sources and utility commands of targets before it."""
        waits: list[_Wait] = []
        for compile_ in self.members[owner].compiles:
            for dependency, why in after.items():
                waits.extend(
                    _ordered_wait(compile_, custom, why, self._command_of(custom, dependency))
                    for custom in self._gating(dependency)
                )
        return waits

    def ordered_ends(self, owner: int, after: dict[int, _Reason]) -> list[_Wait]:
        """A link and a custom command wait for what each target before theirs ends with."""
        own = self.members[owner]
        waits: list[_Wait] = []
        for dependency, why in after.items():
            ended = self.members.get(dependency, _Members()).ended()
            for link in own.links:
                waits.extend(_ordered_wait(link, action, why) for action in ended)
            for custom in own.customs:
                note = self._command_of(custom, owner)
                waits.extend(_ordered_wait(custom, action, why, note) for action in ended)
        return waits

    def build_events(self, owner: int) -> list[_Wait]:
        """A build event runs before or after the link of its target, as their times say.

        Which side of the link it is on is not in the facts, so the times decide.
        """
        own = self.members[owner]
        waits: list[_Wait] = []
        for event in own.build_events:
            for link in own.links:
                event_first = _ran_first(self.actions[event], self.actions[link])
                if event_first == _ran_first(self.actions[link], self.actions[event]):
                    continue
                side, waiter, waited = (
                    ("before", link, event) if event_first else ("after", event, link)
                )
                if not _could_wait(self.actions, waiter, waited):
                    continue
                label, name = self.actions[event].label, self.targets.names[owner]
                waits.append(
                    _Wait(
                        waiter=waiter,
                        waited=waited,
                        rule="target",
                        reason=_Reason(
                            text=f"{label} is a build event of {name}, run {side} its link",
                            facts=(
                                ("command", self.actions[event].first_command),
                                ("target", owner),
                            ),
                        ),
                    )
                )
        return waits

    def _gating(self, target: int) -> list[int]:
        """The custom commands of the target that a compile waits for."""
        members = self.members.get(target, _Members())
        return members.gating(utility=target in self.targets.utilities)

    def _command_of(self, custom: int, owner: int) -> tuple[str, _Fact]:
        """The note and the fact a wait on the order of targets adds for a custom command."""
        note = f"{self.actions[custom].label} is a command of {self.targets.names[owner]}"
        return note, ("command", self.actions[custom].first_command)


def _members(
    targets: _Targets, belongs_to: list[_Edge], actions: dict[int, _Action]
) -> dict[int, _Members]:
    """The actions of each target fact, from the ``belongs_to`` edges."""
    found: dict[int, _Members] = {}
    for edge in belongs_to:
        action = actions[edge.source]
        own = found.setdefault(targets.fact_of_node[edge.target], _Members())
        if action.kind == "compile":
            own.compiles.append(edge.source)
        elif action.kind == "link":
            own.links.append(edge.source)
        elif action.kind == "custom":
            own.customs.append(edge.source)
            if edge.origin == "measured":
                own.build_events.append(edge.source)
    return found


def _closure(
    start: int, ordered_after: dict[int, list[_TargetEdge]]
) -> dict[int, list[_TargetEdge]]:
    """Every target ``start`` is ordered after, each with the shortest chain of ``depends``."""
    paths: dict[int, list[_TargetEdge]] = {}
    queue = deque([start])
    while queue:
        current = queue.popleft()
        for hop in ordered_after.get(current, []):
            dependency = hop.dependency
            if dependency is None or dependency == start or dependency in paths:
                continue
            paths[dependency] = [*paths.get(current, []), hop]
            queue.append(dependency)
    return paths


def _ordered_wait(
    waiter: int, waited: int, why: _Reason, note: tuple[str, _Fact] | None = None
) -> _Wait:
    """A wait that CMake's build order gives; ``note`` adds a sentence and a fact to ``why``."""
    if note is not None:
        text, fact = note
        why = _Reason(text=f"{why.text}; {text}", facts=(*why.facts, fact), backtrace=why.backtrace)
    return _Wait(waiter=waiter, waited=waited, rule="target", reason=why)


def _could_wait(actions: dict[int, _Action], waiter: int, waited: int) -> bool:
    """Whether the measured times allow ``waiter`` to have waited for ``waited``."""
    return actions[waited].end_ms - actions[waiter].start_ms <= _SLACK_MS


def _ran_first(first: _Action, second: _Action) -> bool:
    """Whether ``first`` ended by the start of ``second``, or at least started before it."""
    return first.end_ms <= second.start_ms or first.start_ms < second.start_ms


def _reason(
    hops: list[_TargetEdge], names: dict[int, str], direct: dict[tuple[int, int], _TargetEdge]
) -> _Reason:
    """Why the first target of a chain of edges waits for the last: the edges, and a sentence.

    The sentence names a call in a ``CMakeLists.txt`` only when the chain is
    one edge and a ``direct`` edge joins its two targets; otherwise it says
    that CMake orders them.
    """
    first, last = hops[0], hops[-1]
    assert first.dependency is not None and last.dependency is not None  # chained edges have one
    nearest = direct.get((first.dependent, first.dependency))
    name, end = names[first.dependent], names[last.dependency]
    if len(hops) == 1 and nearest is not None:
        text = f"{name} {_PHRASE[nearest.kind]} {end}{nearest.where}"
    else:
        text = f"CMake orders {name} after {end}"
        if len(hops) > 1:
            through = ", ".join(names[hop.dependency] for hop in hops[:-1] if hop.dependency)
            text += f", through {through}"
    ids = [hop.id for hop in hops] + ([nearest.id] if nearest is not None else [])
    return _Reason(
        text=text,
        facts=tuple(("target_edge", edge_id) for edge_id in ids),
        backtrace=nearest.backtrace if nearest is not None else None,
    )


def _session_waits(actions: dict[int, _Action]) -> list[_Wait]:
    """Tests of a session that never overlapped ran one after another; each waited for the last."""
    sessions: dict[int, list[int]] = {}
    for node_id, action in actions.items():
        if action.kind == "test":
            sessions.setdefault(action.session_id, []).append(node_id)
    waits: list[_Wait] = []
    for tests in sessions.values():
        tests.sort(key=lambda t: (actions[t].start_ms, actions[t].first_command))
        pairs = list(pairwise(tests))
        overlapped = any(actions[a].end_ms - actions[b].start_ms > _SLACK_MS for a, b in pairs)
        if not pairs or overlapped:
            continue
        waits.extend(
            _Wait(
                waiter=b,
                waited=a,
                rule="session",
                reason=_Reason(
                    text="ctest ran the tests one after another",
                    facts=(
                        ("command", actions[a].first_command),
                        ("command", actions[b].first_command),
                    ),
                ),
            )
            for a, b in pairs
        )
    return waits


def _break_cycles(kept: dict[tuple[int, int], _Wait], actions: dict[int, _Action]) -> list[str]:
    """Drop the weakest edge of each cycle until there is none; a tie goes to the first found."""
    warnings: list[str] = []
    while True:
        sorter: TopologicalSorter[int] = TopologicalSorter()
        for waiter, waited in kept:
            sorter.add(waiter, waited)
        try:
            sorter.prepare()
            return warnings
        except CycleError as exc:
            cycle: list[int] = exc.args[1]
        # In a CycleError each node is a predecessor, here something waited for, of the next.
        on_cycle = [(cycle[i + 1], cycle[i]) for i in range(len(cycle) - 1)]
        weakest = max(
            (key for key in on_cycle if key in kept),
            key=lambda key: list(_CAUSES).index(kept[key].rule),
        )
        del kept[weakest]
        waiter, waited = (actions[end].label for end in weakest)
        warnings.append(f"{waiter} waiting for {waited} dropped: it closes a cycle")


def _write(
    conn: Connection,
    kept: dict[tuple[int, int], _Wait],
    actions: dict[int, _Action],
    warnings: list[str],
) -> None:
    """Write the waits in the order of the keys of their ends, and the warnings."""
    waits = sorted(kept.values(), key=lambda w: (actions[w.waiter].key, actions[w.waited].key))
    conn.executemany(
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text, reason_backtrace_id)"
        " VALUES ('waited_for', ?, 'action', ?, 'action', 'modeled', ?, ?)",
        [(w.waiter, w.waited, w.reason.text, w.reason.backtrace) for w in waits],
    )
    this_edge = "FROM edges WHERE type = 'waited_for' AND source_id = ? AND target_id = ?"
    conn.executemany(
        f"INSERT INTO edge_waits (edge_id, cause) SELECT id, ? {this_edge}",
        [(_CAUSES[w.rule], w.waiter, w.waited) for w in waits],
    )
    conn.executemany(
        insert_edge_facts(
            f"SELECT id AS edge_id, ? AS position, ? AS fact_type, ? AS fact_id {this_edge}"
        ),
        [
            (position, fact_type, row, w.waiter, w.waited)
            for w in waits
            for position, (fact_type, row) in enumerate(w.reason.facts)
        ],
    )
    conn.executemany(
        "INSERT INTO warnings (source, text) VALUES ('schedule', ?)", [(w,) for w in warnings]
    )
