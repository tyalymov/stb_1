"""Report databases made from runs, for tests that read the facts with SQL."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import get_args

from longpole import database
from longpole.database import Connection, Value
from longpole.facts import write_facts
from longpole.run import Run, Session, SessionKind


def report_db(tmp_path: Path, run: Run) -> Connection:
    """A new report at ``tmp_path/report.db`` holding the facts of the run, left open."""
    conn = database.create(tmp_path / "report.db")
    write_facts(conn, run)
    return conn


def rows(conn: Connection, sql: str) -> list[tuple[Value, ...]]:
    """Every row the query gives, in its order."""
    return database.read(conn, sql).rows


def with_sessions(run: Run) -> Run:
    """The run with one session for each kind its commands name, as a stored run has.

    Hand-made runs of ``tests.support.runs`` have no sessions, and the report
    refers every command to its session. Each session spans its commands.
    """
    sessions: list[Session] = []
    for kind in get_args(SessionKind):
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
