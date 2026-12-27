"""The first step of the core: group the commands into actions, and give every target a node.

:func:`add_actions` reads the commands that :func:`longpole.facts.write_facts`
wrote and groups them into action nodes. Commands of one session with the same
key make one action:

    kind     key                                    commands with that key
    compile  compile:<target>:<root>:<source path>  the compiles of one source of a target
    link     link:<target>                          rm, ar, ranlib, touch and the link itself
    custom   custom:<root>:<output>,...             the commands with these outputs, in any order
    custom   custom:#<command key>                  one command with no outputs
    test     test:<name>                            every run of the test, as ctest --repeat makes
    test     test:<name>#<command key>              one run of a name listed more than once
    install  install                                the install scripts of a session

``<target>`` is the File API id of the target the snippet names, or the name
itself when the run knows no single target of that name. A comma or a backslash
in an output has a backslash before it. Keys come from these facts, never from
order, so two reports of a build can be compared by them. The same key in a
later session is another action, with ``@<session kind>`` after the key.

Wrappers (``configure``, ``generate``, ``build``, ``cmakeBuild``, ``ctest``)
make no action, since a wrapper spans its children and would outweigh them on
a longest path; their ``commands.action_id`` stays NULL. The exception is
``cmakeInstall``: when its session recorded no per-script ``install`` command,
it is the install action.

An action ``failed`` when its last command exited non-zero and was
``executed`` otherwise. A test action points at the listed test of its name,
unless several have the name or the run and the listing name different
configurations. ``passed`` tells whether its last run exited with 0.

:func:`add_targets` gives each row of ``target_facts`` a node, ``target:<File
API id>``, so that later steps and plugins can join to any target.

Commands that cannot be grouped, target names that are unknown or shared, and
keys that repeat in another session leave a warning with source ``graph``.

Example, a run whose File API lists target ``a`` with id ``a::@1``, and whose
build session compiled ``a.c`` for it (``build:1``) and linked it with ``ar``
and ``ranlib`` (``build:2`` and ``build:3``):

    core.build(conn)
    database.read(conn, "SELECT n.key, a.kind, group_concat(c.key) FROM actions a"
                        " JOIN nodes n ON n.id = a.node_id"
                        " JOIN commands c ON c.action_id = a.node_id GROUP BY n.key")
    # rows=[("compile:a::@1:source:a.c", "compile", "build:1"),
    #       ("link:a::@1", "link", "build:2,build:3")]
    database.read(conn, "SELECT key FROM nodes WHERE type = 'target'")
    # rows=[("target:a::@1",)]
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from longpole.database import Connection

TARGETS_BY_NAME: Final = """
SELECT name, MIN(id) AS target_fact_id FROM target_facts WHERE imported = 0
GROUP BY name HAVING COUNT(*) = 1
"""
"""The target fact of each name that one non-imported target has. A command names its
target by name, so only such a name ties the command to a target."""


def first_commands(condition: str = "TRUE") -> str:
    """A ``SELECT`` of the first command of each action, by start time and then id.

    Only the commands that meet ``condition``, over ``commands c``, count. The
    rows have every column of ``commands``.
    """
    return (
        "SELECT * FROM (SELECT c.*, ROW_NUMBER() OVER"
        " (PARTITION BY c.action_id ORDER BY c.start_ms, c.id) AS place FROM commands c"
        f" WHERE c.action_id IS NOT NULL AND {condition}) ordered WHERE place = 1"
    )


@dataclass(frozen=True, kw_only=True)
class _Command:
    """The facts of a command that decide its action."""

    id: int
    key: str
    session_id: int
    session_kind: str
    start_ms: int
    role: str
    result: int | None
    target_name: str | None
    source: str | None
    test_name: str | None
    # The tests of the listing with the name and configuration of the run; the id is of one
    # only when it is the only one.
    listed: int
    test_id: int | None
    outputs: tuple[str, ...]


class _Warnings:
    """The graph warnings in the order they were given, each text once."""

    def __init__(self) -> None:
        """Start with no warnings."""
        self.texts: list[str] = []
        # The set keeps the check of a repeated text cheap on a build of many commands.
        self._seen: set[str] = set()

    def add(self, text: str) -> None:
        """Keep ``text`` unless it was given before."""
        if text not in self._seen:
            self._seen.add(text)
            self.texts.append(text)


@dataclass(frozen=True, kw_only=True)
class _Group:
    """The commands of one action in start order, with the key and kind their facts give."""

    key: str
    kind: str
    commands: tuple[_Command, ...]


def add_actions(conn: Connection) -> None:
    """Write an action node for each group of commands, and point the commands at it.

    It runs first among the steps that write nodes, inside the caller's transaction.
    """
    warnings = _Warnings()
    ids = _ids_of_targets(conn, warnings)
    taken: dict[str, str] = {}
    actions: list[tuple[str, _Group]] = []
    for group in _groups(_commands(conn), ids, warnings):
        key, session = group.key, group.commands[0].session_kind
        if key in taken:
            # The same key in a later session is not the same action; rare, so only say so.
            warnings.add(f"{key} is in sessions {taken[key]} and {session}")
            key = f"{key}@{session}"
        else:
            taken[key] = session
        actions.append((key, group))
    _write(conn, actions)
    conn.executemany(
        "INSERT INTO warnings (source, text) VALUES ('graph', ?)", [(w,) for w in warnings.texts]
    )


def add_targets(conn: Connection) -> None:
    """Write a target node for every target fact, imported ones too."""
    conn.execute(
        "INSERT INTO nodes (type, key)"
        " SELECT 'target', 'target:' || fileapi_id FROM target_facts ORDER BY id"
    )
    conn.execute(
        "INSERT INTO targets (node_id, target_fact_id)"
        " SELECT n.id, t.id FROM target_facts t JOIN nodes n ON n.key = 'target:' || t.fileapi_id"
    )


def _commands(conn: Connection) -> list[_Command]:
    """Every command in start order, ties broken by id, with its outputs as ``root:path``."""
    outputs: dict[int, list[str]] = {}
    for command_id, output in conn.execute(
        "SELECT o.command_id, p.root || ':' || p.path FROM command_outputs o"
        " JOIN paths p ON p.id = o.path_id ORDER BY o.command_id, o.position"
    ):
        outputs.setdefault(command_id, []).append(output)
    # CMake ignores the case of a configuration name.
    rows = conn.execute(
        "SELECT c.id, c.key, c.session_id, s.kind, c.start_ms, c.role, c.result, c.target_name,"
        " p.root || ':' || p.path, c.test_name, COUNT(t.id),"
        " CASE WHEN COUNT(t.id) = 1 THEN MIN(t.id) END"
        " FROM commands c JOIN sessions s ON s.id = c.session_id"
        " LEFT JOIN paths p ON p.id = c.source_path_id"
        " LEFT JOIN tests t ON t.name = c.test_name"
        " AND COALESCE(t.config = c.config COLLATE NOCASE, TRUE)"
        " GROUP BY c.id ORDER BY c.start_ms, c.id"
    )
    return [
        _Command(
            id=command_id,
            key=key,
            session_id=session_id,
            session_kind=session_kind,
            start_ms=start_ms,
            role=role,
            result=result,
            target_name=target_name,
            source=source,
            test_name=test_name,
            listed=listed,
            test_id=test_id,
            outputs=tuple(outputs.get(command_id, ())),
        )
        for (
            command_id,
            key,
            session_id,
            session_kind,
            start_ms,
            role,
            result,
            target_name,
            source,
            test_name,
            listed,
            test_id,
        ) in rows
    ]


def _ids_of_targets(conn: Connection, warnings: _Warnings) -> dict[str, str | None]:
    """File API ids by the name of each non-imported target; ``None`` for a shared name."""
    ids: dict[str, str | None] = {}
    for (name,) in conn.execute(
        "SELECT name FROM target_facts WHERE imported = 0"
        " GROUP BY name HAVING COUNT(*) > 1 ORDER BY MIN(id)"
    ):
        warnings.add(f"target name {name} belongs to several targets; commands not tied")
        ids[name] = None
    ids.update(
        conn.execute(
            f"SELECT u.name, tf.fileapi_id FROM ({TARGETS_BY_NAME}) u"
            " JOIN target_facts tf ON tf.id = u.target_fact_id"
        )
    )
    return ids


def _groups(
    commands: Iterable[_Command], ids: dict[str, str | None], warnings: _Warnings
) -> list[_Group]:
    """Group the commands, each of a session and a key, in order of their first command.

    A ``cmakeInstall`` command joins a group only when its session has no
    ``install`` command, so the per-script commands win over their wrapper.
    """
    groups: dict[tuple[int, str], tuple[str, list[_Command]]] = {}
    stand_ins: dict[tuple[int, str], tuple[str, list[_Command]]] = {}
    for command in commands:
        found = _key_and_kind(command, ids, warnings)
        if found is None:
            continue
        key, kind = found
        where = stand_ins if command.role == "cmakeInstall" else groups
        where.setdefault((command.session_id, key), (kind, []))[1].append(command)
    made = [
        _Group(key=key, kind=kind, commands=tuple(group))
        for (_, key), (kind, group) in (stand_ins | groups).items()
    ]
    return sorted(made, key=lambda g: (g.commands[0].start_ms, g.commands[0].id))


def _key_and_kind(
    command: _Command, ids: dict[str, str | None], warnings: _Warnings
) -> tuple[str, str] | None:
    """The key and kind of the action a command belongs to, or ``None`` when it makes none."""
    role = command.role
    if role in ("compile", "link"):
        name = command.target_name
        if name is None or (role == "compile" and command.source is None):
            warnings.add(f"{command.key}: a {role} without a target or source; no action")
            return None
        if name not in ids:
            warnings.add(f"target {name} is not in the run's target graph; ids use its name")
        target = ids.get(name) or name
        if role == "compile":
            return f"compile:{target}:{command.source}", "compile"
        return f"link:{target}", "link"
    if role == "custom":
        if not command.outputs:
            return f"custom:#{command.key}", "custom"
        escaped = (
            o.replace("\\", "\\\\").replace(",", "\\,") for o in sorted(set(command.outputs))
        )
        return "custom:" + ",".join(escaped), "custom"
    if role == "test":
        if command.test_name is None:
            warnings.add(f"{command.key}: a test command without a test name; no action")
            return None
        key = f"test:{command.test_name}"
        if command.listed > 1:
            # Nothing in the record of a run says which of them it is.
            warnings.add(f"{key} is listed several times; runs kept apart, no program or target")
            return f"{key}#{command.key}", "test"
        return key, "test"
    if role in ("install", "cmakeInstall"):
        # One key: a session has at most one install action.
        return "install", "install"
    return None


def _write(conn: Connection, actions: list[tuple[str, _Group]]) -> None:
    """Write the nodes and actions, and set ``action_id`` on each of their commands."""
    conn.executemany(
        "INSERT INTO nodes (type, key) VALUES ('action', ?)", [(key,) for key, _ in actions]
    )
    conn.executemany(
        "INSERT INTO actions (node_id, kind, session_id, outcome, test_id, passed)"
        " SELECT id, ?, ?, ?, ?, ? FROM nodes WHERE key = ?",
        [_action_row(key, group) for key, group in actions],
    )
    conn.executemany(
        "UPDATE commands SET action_id = (SELECT id FROM nodes WHERE key = ?) WHERE id = ?",
        [(key, command.id) for key, group in actions for command in group.commands],
    )


def _action_row(key: str, group: _Group) -> tuple[str | int | None, ...]:
    """The parameters of the ``actions`` row of a group, in the order of ``_write``'s insert."""
    first, last = group.commands[0], group.commands[-1]
    return (
        group.kind,
        first.session_id,
        "failed" if last.result not in (0, None) else "executed",
        first.test_id,
        None if group.kind != "test" or last.result is None else int(last.result == 0),
        key,
    )
