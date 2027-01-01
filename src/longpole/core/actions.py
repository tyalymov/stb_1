"""The first step of the core: commands grouped into actions, and a node for every target.

``docs/graph.md`` has the kinds, the keys and the warnings.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from longpole.database import Connection

# The target fact of each name that one non-imported target has. A command names its
# target by name, so only such a name ties the command to a target.
TARGETS_BY_NAME: Final = """
SELECT name, MIN(id) AS target_fact_id FROM target_facts WHERE imported = 0
GROUP BY name HAVING COUNT(*) = 1
"""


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
    id: int
    key: str
    session_id: int
    session_kind: str
    role: str
    result: int | None
    target_name: str | None
    source: str | None
    test_name: str | None
    config: str | None
    # The tests of the listing with the name of the run; test_id is set only when there is one
    # and it has the configuration of the run.
    listed: int
    listed_config: str | None
    test_id: int | None
    outputs: tuple[str, ...]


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
    warnings: dict[str, None] = {}  # each text once, in the order given
    ids = _ids_of_targets(conn, warnings)
    taken: dict[str, str] = {}
    actions: list[tuple[str, _Group]] = []
    for group in _groups(_commands(conn), ids, warnings):
        key, session = group.key, group.commands[0].session_kind
        if key in taken:
            # The same key in a later session is not the same action; rare, so only say so.
            warnings[f"{key} is in sessions {taken[key]} and {session}"] = None
            key = f"{key}@{session}"
        else:
            taken[key] = session
        actions.append((key, group))
    _write(conn, actions)
    conn.executemany(
        "INSERT INTO warnings (source, text) VALUES ('graph', ?)", [(w,) for w in warnings]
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
        "SELECT c.id, c.key, c.session_id, s.kind, c.role, c.result, c.target_name,"
        " p.root || ':' || p.path, c.test_name, c.config, COUNT(t.id), MIN(t.config),"
        " CASE WHEN COUNT(t.id) = 1"
        " AND COALESCE(MIN(t.config) = c.config COLLATE NOCASE, TRUE) THEN MIN(t.id) END"
        " FROM commands c JOIN sessions s ON s.id = c.session_id"
        " LEFT JOIN paths p ON p.id = c.source_path_id"
        " LEFT JOIN tests t ON t.name = c.test_name AND c.role = 'test'"
        " GROUP BY c.id ORDER BY c.start_ms, c.id"
    )
    return [
        _Command(
            id=command_id,
            key=key,
            session_id=session_id,
            session_kind=session_kind,
            role=role,
            result=result,
            target_name=target_name,
            source=source,
            test_name=test_name,
            config=config,
            listed=listed,
            listed_config=listed_config,
            test_id=test_id,
            outputs=tuple(outputs.get(command_id, ())),
        )
        for (
            command_id,
            key,
            session_id,
            session_kind,
            role,
            result,
            target_name,
            source,
            test_name,
            config,
            listed,
            listed_config,
            test_id,
        ) in rows
    ]


def _ids_of_targets(conn: Connection, warnings: dict[str, None]) -> dict[str, str | None]:
    """File API ids by the name of each non-imported target; ``None`` for a shared name."""
    ids: dict[str, str | None] = {}
    for (name,) in conn.execute(
        "SELECT name FROM target_facts WHERE imported = 0"
        " GROUP BY name HAVING COUNT(*) > 1 ORDER BY MIN(id)"
    ):
        warnings[f"target name {name} belongs to several targets; commands not tied"] = None
        ids[name] = None
    ids.update(
        conn.execute(
            f"SELECT u.name, tf.fileapi_id FROM ({TARGETS_BY_NAME}) u"
            " JOIN target_facts tf ON tf.id = u.target_fact_id"
        )
    )
    return ids


def _groups(
    commands: Sequence[_Command], ids: dict[str, str | None], warnings: dict[str, None]
) -> list[_Group]:
    """Commands arrive in start order, so each group takes the place of its first command."""
    scripted = {c.session_id for c in commands if c.role == "install"}
    selected = (c for c in commands if c.role != "cmakeInstall" or c.session_id not in scripted)
    groups: dict[tuple[int, str, str], list[_Command]] = {}
    for command in selected:
        found = _key_and_kind(command, ids, warnings)
        if found is not None:
            key, kind = found
            groups.setdefault((command.session_id, key, kind), []).append(command)
    return [
        _Group(key=key, kind=kind, commands=tuple(group))
        for (_, key, kind), group in groups.items()
    ]


def _key_and_kind(
    command: _Command, ids: dict[str, str | None], warnings: dict[str, None]
) -> tuple[str, str] | None:
    """The key and kind of the action a command belongs to, or ``None`` when it makes none."""
    role = command.role
    if role in ("compile", "link"):
        name = command.target_name
        if name is None or (role == "compile" and command.source is None):
            warnings[f"{command.key}: a {role} without a target or source; no action"] = None
            return None
        if name not in ids:
            warnings[f"target {name} is not in the run's target graph; ids use its name"] = None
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
            warnings[f"{command.key}: a test command without a test name; no action"] = None
            return None
        name = command.test_name.replace("\\", "\\\\").replace("#", "\\#")
        key = f"test:{name}"
        if command.listed > 1:
            # Nothing in the record of a run says which of them it is.
            warnings[f"{key} is listed several times; runs kept apart, no program or target"] = None
            return f"{key}#{command.key}", "test"
        if not command.listed:
            warnings[f"test {command.test_name} ran but is not in the test listing"] = None
        elif command.test_id is None:
            warnings[
                f"test {command.test_name} ran in configuration {command.config}"
                f" but is listed for {command.listed_config}; no program or target"
            ] = None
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
        "INSERT INTO actions (node_id, kind, session_id, outcome, test_id)"
        " SELECT id, ?, ?, ?, ? FROM nodes WHERE key = ?",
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
        key,
    )
