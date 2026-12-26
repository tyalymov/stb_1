"""The report database: the one module that knows the engine is SQLite.

A report is one SQLite file whose tables are described in ``schema.sql``, next
to this module. Everything else in longpole writes it with ``execute`` and
``executemany`` on the connection and SQL that avoids what only SQLite has,
and gets what is particular to SQLite from here:

- foreign keys, which SQLite enforces only when each connection asks;
- transactions and savepoints, opened explicitly, since the connection runs
  with ``isolation_level=None`` and Python starts none by itself;
- :func:`read`, which lets a statement read and nothing else. Plugins read
  through it, so they cannot change the facts or end the transaction around
  them, and so does the ``query`` command, which runs any SQL a user gives;
- a read-only open for ``query``, the second line behind :func:`read`: SQLite
  refuses to write the report, and the connection may attach no database,
  so neither ``ATTACH`` nor ``VACUUM INTO`` can create another file.

Example, with the values a first report gets:

    conn = database.create(Path("report.db.tmp"))
    with database.transaction(conn):
        conn.execute("UPDATE meta SET build = ?, key = ?", ("2026-12-20_19-46-45.103", "k1"))
    database.read(conn, "SELECT build, schema_version FROM meta")
    # Result(columns=("build", "schema_version"),
    #        rows=[("2026-12-20_19-46-45.103", 1)])
    database.read(conn, "DELETE FROM meta")
    # QueryError: a query may only read; this one would change the report or the connection
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TypeAlias

from longpole import __version__
from longpole.errors import QueryError, ReportFormatError

SCHEMA_VERSION: Final = 1
"""Version of ``schema.sql``; ``meta.schema_version`` holds it."""

_SCHEMA: Final = Path(__file__).with_name("schema.sql")

Connection: TypeAlias = sqlite3.Connection
"""An open report; callers write through its ``execute`` and ``executemany``."""

IntegrityError: TypeAlias = sqlite3.IntegrityError
"""What a write that breaks a constraint of the schema raises."""

Value: TypeAlias = int | float | str | bytes | None
"""A value as a column of the database holds it."""

_READ_ACTIONS: Final = frozenset(
    {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
)
"""What SQLite asks the authorizer about for a statement that only reads."""

_SCHEMA_PRAGMAS: Final = frozenset(
    {
        "table_info",
        "table_xinfo",
        "table_list",
        "index_list",
        "index_info",
        "index_xinfo",
        "foreign_key_list",
    }
)
"""Pragmas that describe the schema and never change anything, as in
``SELECT * FROM pragma_table_info('meta')``."""


@dataclass(frozen=True, kw_only=True)
class Result:
    """The rows of a query, with the names of its columns.

    Attributes:
        columns: Column names, in the order the query gives them.
        rows: The rows, in the order the query gives them.
    """

    columns: tuple[str, ...]
    rows: list[tuple[Value, ...]]


def create(path: Path) -> Connection:
    """Make a new report at ``path`` with every table of the schema and its one ``meta`` row.

    The lookup tables are filled. The caller fills the rest and closes the
    connection. A failure can leave a partial file behind, which the caller
    removes.

    Raises:
        FileExistsError: ``path`` exists; a report is never written over in place.
    """
    if path.exists():
        raise FileExistsError(f"{path} exists")
    conn = _connect(str(path), uri=False)
    conn.executescript(f"BEGIN;\n{_SCHEMA.read_text(encoding='utf-8')}\nCOMMIT;")
    conn.execute(
        "INSERT INTO meta (id, schema_version, longpole_version, created_ms) VALUES (1, ?, ?, ?)",
        (SCHEMA_VERSION, __version__, time.time_ns() // 1_000_000),
    )
    return conn


def open_read_only(path: Path) -> Connection:
    """Open an existing report so that no statement can change it or create another file.

    SQLite refuses every write to the file, and the connection may attach no
    database, which ``ATTACH`` and ``VACUUM INTO`` need.

    Raises:
        ReportFormatError: ``path`` does not exist, is not a SQLite file, has no
            ``meta`` row, or holds another schema version.
    """
    if not path.is_file():
        raise ReportFormatError(f"{path} does not exist")
    conn = _connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    try:
        row = conn.execute("SELECT schema_version FROM meta").fetchone()
    except sqlite3.Error as exc:
        conn.close()
        raise ReportFormatError(f"{path} is not a longpole report: {exc}") from exc
    if row is None or row[0] != SCHEMA_VERSION:
        conn.close()
        found = "no version" if row is None else f"version {row[0]}"
        raise ReportFormatError(
            f"{path} has schema {found}; this longpole reads version {SCHEMA_VERSION}"
        )
    return conn


@contextmanager
def transaction(conn: Connection) -> Generator[None]:
    """Run the block in one transaction: commit when it ends, roll back when it raises."""
    conn.execute("BEGIN")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


@contextmanager
def savepoint(conn: Connection) -> Generator[None]:
    """Run the block so that, when it raises, everything it wrote is undone and the error goes on.

    Inside a transaction it keeps the work before it. Outside one it is a
    transaction of its own. Savepoints nest.
    """
    conn.execute("SAVEPOINT block")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO block")
        conn.execute("RELEASE block")
        raise
    conn.execute("RELEASE block")


def read(conn: Connection, sql: str, params: Sequence[Value] = ()) -> Result:
    """Run one statement that only reads, and return all of its rows.

    A statement may select, call functions and recurse, and read the schema
    through ``sqlite_master`` and the schema pragmas. Anything else, such as a
    write, ``COMMIT``, ``SAVEPOINT``, ``ATTACH`` or ``PRAGMA foreign_keys``, is
    refused before it runs, so it changes nothing.

    Raises:
        QueryError: The statement is refused, is not valid SQL, names what the
            schema does not have, or is more than one statement.
    """
    refused = False

    def authorize(action: int, arg1: str | None, *_: str | None) -> int:
        nonlocal refused
        allowed = action in _READ_ACTIONS or (
            # SQLite hands over the name of a PRAGMA statement as the query spells it.
            action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _SCHEMA_PRAGMAS
        )
        if allowed:
            return sqlite3.SQLITE_OK
        refused = True
        return sqlite3.SQLITE_DENY

    conn.set_authorizer(authorize)
    try:
        cursor = conn.execute(sql, params)
        rows: list[tuple[Value, ...]] = cursor.fetchall()
    except sqlite3.Error as exc:
        if refused:
            raise QueryError(
                "a query may only read; this one would change the report or the connection"
            ) from exc
        raise QueryError(str(exc)) from exc
    finally:
        # Setting the authorizer also expires the statements prepared under the old one,
        # so a cached write cannot skip the check, and the writers are free again.
        conn.set_authorizer(None)
    if cursor.description is None:
        raise QueryError("query returned no columns; pass one SELECT, WITH or PRAGMA statement")
    columns = tuple(column[0] for column in cursor.description)
    return Result(columns=columns, rows=rows)


def _connect(database: str, *, uri: bool) -> Connection:
    """Open a connection with the settings every report connection needs."""
    conn = sqlite3.connect(database, uri=uri, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
