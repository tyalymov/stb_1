"""The report database, ``docs/schema.md``: the one module that imports ``sqlite3``."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TypeAlias

from longpole import __version__
from longpole.errors import LongpoleError, QueryError
from longpole.store import Tree

SCHEMA_VERSION: Final = 1

Connection: TypeAlias = sqlite3.Connection

IntegrityError: TypeAlias = sqlite3.IntegrityError

Value: TypeAlias = int | float | str | bytes | None


@dataclass(frozen=True, kw_only=True)
class Result:
    columns: tuple[str, ...]
    rows: list[tuple[Value, ...]]


def create(path: Path, *, build: str, key: str, tree: Tree | None) -> Connection:
    """Make a new report at ``path`` with every table of the schema and its one ``meta`` row.

    The lookup tables are filled. The caller fills the rest and closes the
    connection. A failure can leave a partial file behind, which the caller
    removes.
    """
    conn = _connect(str(path), uri=False)
    try:
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        conn.executescript(f"BEGIN;\n{schema}\nCOMMIT;")
        conn.execute(
            "INSERT INTO meta (id, schema_version, longpole_version, created_ms, build, key,"
            " cmake_version, generator) VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
            (
                SCHEMA_VERSION,
                __version__,
                time.time_ns() // 1_000_000,
                build,
                key,
                tree.cmake_version if tree is not None else None,
                tree.generator if tree is not None else None,
            ),
        )
    except BaseException:
        conn.close()
        raise
    return conn


def open_read_only(path: Path) -> Connection:
    if not path.is_file():
        raise LongpoleError(f"{path} does not exist")
    conn = _connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT schema_version FROM meta").fetchone()
    except sqlite3.Error as exc:
        conn.close()
        raise LongpoleError(f"{path} is not a longpole report: {exc}") from exc
    if row is None or row[0] != SCHEMA_VERSION:
        conn.close()
        found = "no version" if row is None else f"version {row[0]}"
        raise LongpoleError(
            f"{path} has schema {found}; this longpole reads version {SCHEMA_VERSION}"
        )
    return conn


@contextmanager
def transaction(conn: Connection) -> Generator[None]:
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
    """
    refused = False

    def authorize(action: int, arg1: str | None, *_: str | None) -> int:
        nonlocal refused
        allowed = action in {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_RECURSIVE,
        } or (
            action == sqlite3.SQLITE_PRAGMA
            # SQLite hands over the name of a PRAGMA statement as the query spells it.
            and (arg1 or "").lower()
            in {
                "table_info",
                "table_xinfo",
                "table_list",
                "index_list",
                "index_info",
                "index_xinfo",
                "foreign_key_list",
            }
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
    conn = sqlite3.connect(database, uri=uri, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
