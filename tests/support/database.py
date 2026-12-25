"""Report databases made from runs, for tests that read the facts with SQL."""

from __future__ import annotations

from pathlib import Path

from longpole import database
from longpole.database import Connection, Value
from longpole.facts import write_facts
from longpole.run import Run


def report_db(tmp_path: Path, run: Run) -> Connection:
    """A new report at ``tmp_path/report.db`` holding the facts of the run, left open."""
    conn = database.create(tmp_path / "report.db")
    write_facts(conn, run)
    return conn


def rows(conn: Connection, sql: str) -> list[tuple[Value, ...]]:
    """Every row the query gives, in its order."""
    return database.read(conn, sql).rows
