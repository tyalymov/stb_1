"""Report databases made from runs, for tests that read the facts with SQL."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import get_args

from longpole import core, database
from longpole.database import Connection, Value
from longpole.facts import write_facts
from longpole.model import OperationKind
from longpole.run import Run, Session


def report_db(tmp_path: Path, run: Run) -> Connection:
    """A new report at ``tmp_path/report.db`` holding the facts of the run, left open."""
    conn = database.create(tmp_path / "report.db", build=run.header.build, key=run.header.key)
    write_facts(conn, run)
    return conn


@contextmanager
def built(tmp_path: Path, run: Run) -> Generator[Connection]:
    """A report of the run in ``tmp_path``, with sessions for its commands, after the core."""
    tmp_path.mkdir(exist_ok=True)
    with closing(report_db(tmp_path, with_sessions(run))) as conn:
        core.build(conn)
        yield conn


_FACTS = """
SELECT ef.edge_id, ef.fact_type || ':' || COALESCE(
    c.key, tf.fileapi_id,
    te.kind || ' ' || tt.fileapi_id || ' -> ' || td.fileapi_id,
    t.name)
FROM edge_facts ef LEFT JOIN commands c ON c.id = ef.command_id
LEFT JOIN target_facts tf ON tf.id = ef.target_fact_id
LEFT JOIN target_edges te ON te.id = ef.target_edge_id
LEFT JOIN target_facts tt ON tt.id = te.target_fact_id
LEFT JOIN target_facts td ON td.id = te.dependency_fact_id
LEFT JOIN tests t ON t.id = ef.test_id
ORDER BY ef.edge_id, ef.position
"""


def edge_facts(conn: Connection) -> dict[int, tuple[str, ...]]:
    """The facts of each edge by edge id, in order, each as ``<type>:<what it points at>``.

    A fact points at a command key, a File API id, a test name, or a target
    edge as ``<kind> <dependent> -> <dependency>``, as in
    ``target_edge:links c::@1 -> b::@1``.
    """
    found: dict[int, tuple[str, ...]] = {}
    for edge_id, fact in rows(conn, _FACTS):
        found[int(str(edge_id))] = (*found.get(int(str(edge_id)), ()), str(fact))
    return found


def rows(conn: Connection, sql: str) -> list[tuple[Value, ...]]:
    """Every row the query gives, in its order."""
    return database.read(conn, sql).rows


def with_sessions(run: Run) -> Run:
    """The run with one session for each kind its commands name, as a stored run has.

    Hand-made runs of ``tests.support.runs`` have no sessions, and the report
    refers every command to its session. Each session spans its commands.
    """
    sessions: list[Session] = []
    for kind in get_args(OperationKind):
        commands = [c for c in run.commands if c.session == kind]
        if commands:
            start = min(c.start_ms for c in commands)
            end = max(c.start_ms + c.duration_ms for c in commands)
            sessions.append(
                Session(
                    kind=kind,
                    operation=f"{run.header.key}/{kind}",
                    start_ms=start,
                    duration_ms=end - start,
                    host=None,
                    warnings=(),
                    labels=(),
                )
            )
    return replace(run, sessions=tuple(sessions))
