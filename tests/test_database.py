"""The report database: its settings, its lookups, and what a reader may do with it."""

from __future__ import annotations

from pathlib import Path

import pytest

from longpole import __version__, database
from longpole.errors import QueryError, ReportFormatError

LOOKUPS = {
    "session_kinds": ["configure", "build", "test", "install"],
    "roles": [
        "configure",
        "generate",
        "compile",
        "link",
        "custom",
        "build",
        "cmakeBuild",
        "cmakeInstall",
        "install",
        "ctest",
        "test",
    ],
    "action_kinds": ["compile", "link", "custom", "test", "install"],
    "outcomes": ["executed", "cache_hit", "failed"],
    "placements": ["local", "remote"],
    "phase_names": ["queued", "running", "transferring"],
    "node_types": ["action", "file", "target", "resource"],
    "edge_types": [
        "belongs_to",
        "writes",
        "reads",
        "artifact_of",
        "defined_in",
        "waited_for",
        "uses",
    ],
    "read_kinds": ["explicit", "discovered", "order_only", "tool"],
    "wait_causes": ["data", "order", "session", "resource"],
    "origins": ["measured", "matched", "modeled"],
    "roots": ["source", "build", "external"],
    "target_types": [
        "EXECUTABLE",
        "STATIC_LIBRARY",
        "SHARED_LIBRARY",
        "MODULE_LIBRARY",
        "OBJECT_LIBRARY",
        "INTERFACE_LIBRARY",
        "UTILITY",
        "UNKNOWN_LIBRARY",
    ],
    "target_edge_kinds": ["links", "orders", "compiles_with", "depends"],
    "fact_types": ["command", "target", "target_edge", "test", "session"],
    "warning_sources": ["capture", "store", "graph", "schedule", "plugin"],
    "plugin_statuses": ["ok", "failed"],
}
"""Every lookup with its names in id order, as the model of longpole has them today."""


@pytest.fixture
def report(tmp_path: Path) -> Path:
    """A new report with nothing but the schema, closed."""
    path = tmp_path / "report.db"
    database.create(path).close()
    return path


@pytest.fixture
def conn(tmp_path: Path) -> database.Connection:
    """A new report, open for writing."""
    return database.create(tmp_path / "report.db")


def names(conn: database.Connection, table: str) -> list[str]:
    """The names of a lookup, in id order."""
    rows = conn.execute(f"SELECT name FROM {table} ORDER BY id").fetchall()
    return [row[0] for row in rows]


def test_every_connection_enforces_foreign_keys(report: Path, tmp_path: Path) -> None:
    """SQLite checks foreign keys only when the connection asks, so both opens ask."""
    writer = database.create(tmp_path / "other.db")
    reader = database.open_read_only(report)
    assert writer.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert reader.execute("PRAGMA foreign_keys").fetchone() == (1,)
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        writer.execute(
            "INSERT INTO edge_ends (edge_type, source_type, target_type)"
            " VALUES ('calls', 'action', 'action')"
        )


def test_the_lookups_hold_the_vocabulary_of_the_model(conn: database.Connection) -> None:
    """Each lookup lists exactly the values the model knows, and there are no other lookups."""
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND sql LIKE '%name TEXT NOT NULL UNIQUE,%description TEXT NOT NULL%'"
    ).fetchall()
    assert {row[0] for row in tables} == set(LOOKUPS)
    assert {table: names(conn, table) for table in LOOKUPS} == LOOKUPS


def test_every_lookup_row_has_a_description(conn: database.Connection) -> None:
    """A reader learns the model from the descriptions, so an empty one is refused."""
    for table in LOOKUPS:
        empty = conn.execute(f"SELECT name FROM {table} WHERE NOT description > ''").fetchall()
        assert empty == [], table
    with pytest.raises(database.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO origins (name, description) VALUES ('guessed', '')")


def test_the_allowed_edge_ends_are_those_of_the_model(conn: database.Connection) -> None:
    """``defined_in`` is the one edge type with two kinds of source."""
    rows = conn.execute(
        "SELECT edge_type, source_type, target_type FROM edge_ends ORDER BY id"
    ).fetchall()
    assert rows == [
        ("belongs_to", "action", "target"),
        ("writes", "action", "file"),
        ("reads", "file", "action"),
        ("artifact_of", "file", "target"),
        ("defined_in", "action", "file"),
        ("defined_in", "target", "file"),
        ("waited_for", "action", "action"),
        ("uses", "action", "resource"),
    ]
    with pytest.raises(database.IntegrityError, match="UNIQUE"):
        conn.execute(
            "INSERT INTO edge_ends (edge_type, source_type, target_type)"
            " VALUES ('reads', 'file', 'action')"
        )


def test_meta_is_one_row_of_schema_version_1(conn: database.Connection) -> None:
    """A new report names its longpole and no build yet; a second row is refused."""
    rows = conn.execute(
        "SELECT id, schema_version, longpole_version, created_ms > 0, build, key FROM meta"
    ).fetchall()
    assert rows == [(1, 1, __version__, 1, None, None)]
    with pytest.raises(database.IntegrityError, match="CHECK"):
        conn.execute(
            "INSERT INTO meta (id, schema_version, longpole_version, created_ms)"
            " VALUES (2, 1, 'x', 0)"
        )


def test_meta_has_a_build_and_its_key_or_neither(conn: database.Connection) -> None:
    """A build always lies under a key, and a report without a build has no key."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        conn.execute("UPDATE meta SET build = '2026-12-20_19-46-45.103'")
    conn.execute("UPDATE meta SET build = '2026-12-20_19-46-45.103', key = 'k1'")


def test_the_comments_of_the_schema_stay_in_the_database(conn: database.Connection) -> None:
    """A client reads what a column means from ``sqlite_master``."""
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'meta'").fetchone()[0]
    assert "-- version of this schema; a reader refuses another" in sql


def test_create_refuses_an_existing_file(report: Path) -> None:
    """A report is written to a new file, never over one."""
    with pytest.raises(FileExistsError, match=r"report\.db exists"):
        database.create(report)


def test_a_read_only_report_refuses_any_write(report: Path) -> None:
    """Even a statement that bypasses :func:`database.read` cannot change the file."""
    conn = database.open_read_only(report)
    with pytest.raises(Exception, match="readonly database"):
        conn.execute("UPDATE meta SET build = 'b', key = 'k'")
    assert conn.execute("SELECT build FROM meta").fetchone() == (None,)


def test_a_missing_report_is_refused(tmp_path: Path) -> None:
    """Opening read-only creates nothing."""
    with pytest.raises(ReportFormatError, match=r"nothing\.db does not exist"):
        database.open_read_only(tmp_path / "nothing.db")
    assert not (tmp_path / "nothing.db").exists()


def test_a_file_that_is_no_report_is_refused(tmp_path: Path) -> None:
    """Text is not a SQLite file, and a SQLite file without ``meta`` is not a report."""
    text = tmp_path / "notes.db"
    text.write_text("not a database, just text that is long enough to fill a header\n" * 2)
    with pytest.raises(ReportFormatError, match=r"notes\.db is not a longpole report"):
        database.open_read_only(text)
    other = tmp_path / "other.db"
    conn = database.create(other)
    conn.execute("DROP TABLE meta")
    conn.close()
    with pytest.raises(ReportFormatError, match="no such table: meta"):
        database.open_read_only(other)


def test_another_schema_version_is_refused(tmp_path: Path) -> None:
    """A report of a newer schema is refused, not misread."""
    path = tmp_path / "newer.db"
    conn = database.create(path)
    conn.execute("DROP TABLE meta")
    conn.execute("CREATE TABLE meta (schema_version INTEGER NOT NULL)")
    conn.execute("INSERT INTO meta VALUES (2)")
    conn.close()
    with pytest.raises(ReportFormatError, match="schema version 2; this longpole reads version 1"):
        database.open_read_only(path)


def test_read_returns_the_columns_and_the_rows(conn: database.Connection) -> None:
    """Parameters bind with ``?``, and the rows keep the order the query gives."""
    result = database.read(
        conn, "SELECT name, id FROM placements WHERE name <> ? ORDER BY id DESC", ("x",)
    )
    assert result == database.Result(columns=("name", "id"), rows=[("remote", 2), ("local", 1)])


@pytest.mark.parametrize(
    "sql",
    [
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 3)"
        " SELECT count(*) FROM n",
        "SELECT json_extract('{\"a\": 3}', '$.a')",
        "SELECT count(*) FROM json_each('[1, 2, 3]')",
        "SELECT count(*) FROM sqlite_master WHERE name IN ('meta', 'roles', 'edge_ends')",
        "SELECT count(*) FROM pragma_table_info('edge_ends') WHERE name LIKE '%type'",
    ],
)
def test_read_lets_a_query_read_json_recurse_and_see_the_schema(
    conn: database.Connection, sql: str
) -> None:
    """A client finds paths with a recursive query and the columns of a table through a pragma."""
    assert database.read(conn, sql).rows == [(3,)]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO origins (name, description) VALUES ('guessed', 'A guess.')",
        "UPDATE meta SET longpole_version = 'x'",
        "DELETE FROM origins",
        "DROP TABLE origins",
        "COMMIT",
        "SAVEPOINT s",
        "PRAGMA foreign_keys = OFF",
        "ATTACH 'other.db' AS other",
    ],
)
def test_read_refuses_anything_but_reading(
    conn: database.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """A plugin cannot change the facts, end the transaction or reach another file."""
    monkeypatch.chdir(tmp_path)
    conn.execute("BEGIN")
    with pytest.raises(QueryError, match="a query may only read"):
        database.read(conn, sql)
    assert conn.in_transaction
    assert names(conn, "origins") == LOOKUPS["origins"]
    assert conn.execute("SELECT longpole_version FROM meta").fetchone() == (__version__,)
    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert not (tmp_path / "other.db").exists()


def test_read_refuses_a_write_the_connection_ran_before(conn: database.Connection) -> None:
    """A statement prepared for a writer is checked again, and writers work after a read."""
    insert = "INSERT INTO origins (name, description) VALUES ('guessed', 'A guess.')"
    conn.execute(insert)
    conn.execute("DELETE FROM origins WHERE name = 'guessed'")
    with pytest.raises(QueryError, match="a query may only read"):
        database.read(conn, insert)
    conn.execute(insert)
    assert names(conn, "origins")[-1] == "guessed"


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("SELECT * FROM tree", "no such table: tree"),
        ("SELECT 1; SELECT 2", "one statement at a time"),
        ("SELEC 1", "syntax error"),
    ],
)
def test_read_names_what_is_wrong_with_a_query(
    conn: database.Connection, sql: str, message: str
) -> None:
    """The message of SQLite says what to fix."""
    with pytest.raises(QueryError, match=message):
        database.read(conn, sql)


def test_a_failed_transaction_leaves_nothing(conn: database.Connection) -> None:
    """The error goes on to the caller, and the rows of the block are gone."""
    with pytest.raises(RuntimeError), database.transaction(conn):
        conn.execute("INSERT INTO origins (name, description) VALUES ('guessed', 'A guess.')")
        raise RuntimeError
    assert names(conn, "origins") == LOOKUPS["origins"]
    assert not conn.in_transaction


def test_a_failed_savepoint_undoes_only_its_own_rows(conn: database.Connection) -> None:
    """The transaction around it keeps what came before and goes on."""
    insert = "INSERT INTO origins (name, description) VALUES (?, 'A test value.')"
    with database.transaction(conn):
        conn.execute(insert, ("before",))
        with pytest.raises(database.IntegrityError), database.savepoint(conn):
            conn.execute(insert, ("inside",))
            conn.execute(insert, ("before",))
        with database.savepoint(conn):
            conn.execute(insert, ("kept",))
    assert names(conn, "origins") == [*LOOKUPS["origins"], "before", "kept"]
