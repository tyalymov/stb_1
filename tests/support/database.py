"""Report databases made from runs, for tests that read the facts with SQL."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

from longpole import database
from longpole.core.actions import add_actions, add_targets
from longpole.core.edges import add_edges
from longpole.database import Connection, Value
from longpole.facts import write_facts
from longpole.run import Run


def report_db(tmp_path: Path, run: Run) -> Connection:
    """A new report at ``tmp_path/report.db`` holding the facts of the run, left open."""
    conn = database.create(tmp_path / "report.db", build=run.build, key=run.key, tree=run.tree)
    write_facts(conn, run)
    return conn


@contextmanager
def built(tmp_path: Path, run: Run) -> Generator[Connection]:
    """A report of the run in ``tmp_path``, after the core."""
    tmp_path.mkdir(exist_ok=True)
    with closing(report_db(tmp_path, run)) as conn:
        with database.savepoint(conn):
            add_actions(conn)
            add_targets(conn)
            add_edges(conn)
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


def rows(source: Connection | Path, sql: str, *params: Value) -> list[tuple[Value, ...]]:
    if isinstance(source, Path):
        with closing(database.open_read_only(source)) as conn:
            return rows(conn, sql, *params)
    return database.read(source, sql, params).rows


def one(source: Connection | Path, sql: str, *params: Value) -> tuple[Value, ...]:
    (found,) = rows(source, sql, *params)
    return found
