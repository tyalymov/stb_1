"""The report database: its settings, its lookups, and what a reader may do with it."""

from __future__ import annotations

import re
import sqlite3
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
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY constraint failed"):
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
    with pytest.raises(database.IntegrityError, match="UNIQUE constraint failed: edge_ends"):
        conn.execute(
            "INSERT INTO edge_ends (edge_type, source_type, target_type)"
            " VALUES ('reads', 'file', 'action')"
        )


def test_meta_is_one_row_of_schema_version_1(conn: database.Connection) -> None:
    """A new report names its longpole and no build yet."""
    rows = conn.execute(
        "SELECT id, schema_version, longpole_version, created_ms > 0, build, key FROM meta"
    ).fetchall()
    assert rows == [(1, 1, __version__, 1, None, None)]


def test_meta_takes_a_build_with_its_key(conn: database.Connection) -> None:
    """The writer sets both at once."""
    conn.execute("UPDATE meta SET build = '2026-12-20_19-46-45.103', key = 'k1'")
    assert conn.execute("SELECT build, key FROM meta").fetchone() == (
        "2026-12-20_19-46-45.103",
        "k1",
    )


def test_each_table_comes_after_the_tables_it_refers_to(conn: database.Connection) -> None:
    """A reader of ``schema.sql`` meets every table before a reference to it."""
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid")
    tables = [row[0] for row in rows]
    for i, table in enumerate(tables):
        rows = conn.execute('SELECT "table" FROM pragma_foreign_key_list(?)', (table,))
        assert {row[0] for row in rows} <= {*tables[:i], table}, table


def test_every_row_has_an_integer_surrogate_key(conn: database.Connection) -> None:
    """Each table has a primary key of one INTEGER column, which SQLite makes the row id."""
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    for (table,) in rows.fetchall():
        keys = conn.execute(
            "SELECT type FROM pragma_table_info(?) WHERE pk > 0", (table,)
        ).fetchall()
        assert keys == [("INTEGER",)], table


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
    with pytest.raises(sqlite3.OperationalError, match="readonly database"):
        conn.execute("UPDATE meta SET build = 'b', key = 'k'")
    assert conn.execute("SELECT build FROM meta").fetchone() == (None,)


@pytest.mark.parametrize("sql", ["VACUUM INTO 'copy.db'", "ATTACH 'copy.db' AS copy"])
def test_a_read_only_report_creates_no_other_file(
    report: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """Both need a second database on the connection, and a read-only one may attach none."""
    monkeypatch.chdir(tmp_path)
    conn = database.open_read_only(report)
    with pytest.raises(sqlite3.OperationalError, match="too many attached databases"):
        conn.execute(sql)
    with pytest.raises(QueryError, match="a query may only read"):
        database.read(conn, sql)
    assert not (tmp_path / "copy.db").exists()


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
    """A reader refuses a report of a newer schema."""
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


@pytest.mark.parametrize("name", ["table_info", "TABLE_INFO", "Table_Info"])
def test_read_takes_a_schema_pragma_in_any_case(conn: database.Connection, name: str) -> None:
    """SQL names are not case-sensitive, so neither is the list of schema pragmas."""
    result = database.read(conn, f"PRAGMA {name}(meta)")
    assert "build" in [row[1] for row in result.rows]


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
        "PRAGMA FOREIGN_KEYS = OFF",
        "ATTACH 'other.db' AS other",
    ],
)
def test_read_refuses_anything_but_reading(
    conn: database.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """The report and the connection stay as they were, and no other file appears."""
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
        refused = pytest.raises(database.IntegrityError, match=r"UNIQUE constraint failed: origins")
        with refused, database.savepoint(conn):
            conn.execute(insert, ("inside",))
            conn.execute(insert, ("before",))
        with database.savepoint(conn):
            conn.execute(insert, ("kept",))
    assert names(conn, "origins") == [*LOOKUPS["origins"], "before", "kept"]


@pytest.fixture
def facts(conn: database.Connection) -> database.Connection:
    """A report with valid rows in every fact table, ids starting at 1.

    It has one session with one command, the paths ``.``, ``a.c``, ``a.o`` and
    ``/usr/x.h``, the targets ``app`` and ``m``, two target edges of ``app`` and
    one test.
    """
    conn.executescript(
        """
        INSERT INTO root_spellings (root, position, spelling)
            VALUES ('source', 0, '/w/src'), ('build', 0, '/w/build'), ('build', 1, '/l/build');
        INSERT INTO paths (root, path)
            VALUES ('build', '.'), ('source', 'a.c'), ('build', 'a.o'), ('external', '/usr/x.h');
        INSERT INTO hosts (os_name, logical_cpus) VALUES ('Linux', 16);
        INSERT INTO sessions (kind, operation, start_ms, duration_ms, host_id)
            VALUES ('build', 'k1/build/b1', 1796083201000, 400, 1);
        INSERT INTO session_labels (session_id, position, label) VALUES (1, 0, 'sha:abc');
        INSERT INTO commands (key, session_id, role, command_line, working_dir_path_id,
                              result, start_ms, duration_ms, target_name, source_path_id,
                              language, config, stdout)
            VALUES ('build:0', 1, 'compile', 'cc -c a.c', 1, 0, 1796083201000, 300, 'app', 2,
                    'C', 'Debug', '');
        INSERT INTO command_args (command_id, position, arg) VALUES (1, 0, 'cc'), (1, 1, '-c');
        INSERT INTO command_outputs (command_id, position, path_id, size_bytes)
            VALUES (1, 0, 3, 1024);
        INSERT INTO command_metrics VALUES (1, 2048, 250000, 30000);
        INSERT INTO command_host_load VALUES (1, 100.5, 101.5, NULL, 0.25);
        INSERT INTO command_extra (command_id, name, value_json)
            VALUES (1, 'interruptSignal', '2');
        INSERT INTO backtraces DEFAULT VALUES;
        INSERT INTO frames (backtrace_id, position, path_id, line, command)
            VALUES (1, 0, 2, 3, 'add_executable');
        INSERT INTO target_facts (fileapi_id, name, type, imported, defined_at_backtrace_id)
            VALUES ('app::@1', 'app', 'EXECUTABLE', 0, 1),
                   ('m::@1', 'm', 'UNKNOWN_LIBRARY', 1, NULL);
        INSERT INTO target_labels (target_fact_id, position, label) VALUES (1, 0, 'tool');
        INSERT INTO target_sources (target_fact_id, position, path_id, generated, language)
            VALUES (1, 0, 2, 0, 'C');
        INSERT INTO target_artifacts (target_fact_id, position, path_id) VALUES (1, 0, 3);
        INSERT INTO target_edges (kind, target_fact_id, dependency_fact_id, fragment, backtrace_id)
            VALUES ('links', 1, 2, NULL, 1), ('links', 1, NULL, '-lm', NULL);
        INSERT INTO tests (name, config, program_path_id, defined_at_backtrace_id)
            VALUES ('runs', NULL, 3, 1);
        INSERT INTO test_args (test_id, position, arg) VALUES (1, 0, '/w/build/app');
        INSERT INTO test_properties (test_id, name, value_json) VALUES (1, 'TIMEOUT', '30');
        """
    )
    return conn


def test_the_facts_of_a_run_fit_the_schema(facts: database.Connection) -> None:
    """The rows of every fact table join up through their keys."""
    rows = facts.execute(
        "SELECT c.key, s.kind, h.logical_cpus, w.path, src.path, o.size_bytes, m.max_rss_kib"
        " FROM commands c JOIN sessions s ON s.id = c.session_id"
        " JOIN hosts h ON h.id = s.host_id JOIN paths w ON w.id = c.working_dir_path_id"
        " JOIN paths src ON src.id = c.source_path_id"
        " JOIN command_outputs o ON o.command_id = c.id"
        " JOIN command_metrics m ON m.command_id = c.id"
    ).fetchall()
    assert rows == [("build:0", "build", 16, ".", "a.c", 1024, 2048)]


@pytest.fixture
def graph(facts: database.Connection) -> database.Connection:
    """The facts with a small graph over them, made by the core and one plugin.

    Nodes: 1 the compile of a.c, 2 the file a.c, 3 the file a.o, 4 the target app,
    5 the link of app, 6 a pool. Edges: 1 a.c reads into 1, 2 1 writes a.o, 3 1 belongs to
    app, 4 the link waited for 1, 5 a.o reads into the link (by the plugin).
    """
    facts.executescript(
        """
        INSERT INTO plugins (name, version, status, elapsed_ms) VALUES ('probe', '1.0', 'ok', 5);
        INSERT INTO nodes (type, key, plugin_id) VALUES
            ('action', 'compile:app::@1:source:a.c', NULL), ('file', 'file:source:a.c', NULL),
            ('file', 'file:build:a.o', NULL), ('target', 'target:app::@1', NULL),
            ('action', 'link:app::@1', 1), ('resource', 'resource:pool', 1);
        INSERT INTO actions (node_id, kind, session_id) VALUES (1, 'compile', 1), (5, 'link', 1);
        INSERT INTO action_phases (action_id, phase, duration_ms) VALUES (5, 'queued', 20);
        INSERT INTO files (node_id, path_id, generated) VALUES (2, 2, 0), (3, 3, 1);
        INSERT INTO targets (node_id, target_fact_id) VALUES (4, 1);
        INSERT INTO resources (node_id, name, capacity) VALUES (6, 'pool', 2);
        UPDATE commands SET action_id = 1;
        INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,
                           reason_text, plugin_id) VALUES
            ('reads', 2, 'file', 1, 'action', 'measured', 'build:0 compiles a.c', NULL),
            ('writes', 1, 'action', 3, 'file', 'measured', 'build:0 wrote a.o', NULL),
            ('belongs_to', 1, 'action', 4, 'target', 'measured', 'build:0 names app', NULL),
            ('waited_for', 5, 'action', 1, 'action', 'modeled', 'link app reads a.o', NULL),
            ('reads', 3, 'file', 5, 'action', 'matched', 'the link takes a.o', 1);
        INSERT INTO edge_reads (edge_id, kind) VALUES (1, 'explicit'), (5, 'explicit');
        INSERT INTO edge_waits (edge_id, cause) VALUES (4, 'data');
        INSERT INTO edge_facts (edge_id, position, fact_type, command_id, target_fact_id) VALUES
            (1, 0, 'command', 1, NULL), (2, 0, 'command', 1, NULL),
            (3, 0, 'command', 1, NULL), (3, 1, 'target', NULL, 1),
            (4, 0, 'command', 1, NULL), (5, 0, 'target', NULL, 1);
        INSERT INTO ext (node_id, edge_id, plugin_id, data) VALUES (1, NULL, 1, '{"cached": true}');
        INSERT INTO warnings (source, session_id, plugin_id, text) VALUES
            ('capture', 1, NULL, 'trace file a.json is not there'),
            ('plugin', NULL, 1, 'no trace for build:0');
        """
    )
    return facts


NODE_TYPES = {1: "action", 2: "file", 3: "file", 4: "target", 5: "action", 6: "resource"}
"""The type of each node of the ``graph`` fixture."""


def edge(type_: str, source: int, target: int) -> str:
    """An INSERT of a core edge whose end types are those of the nodes, as a writer copies them."""
    return (
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        f" reason_text) VALUES ('{type_}', {source}, '{NODE_TYPES[source]}', {target},"
        f" '{NODE_TYPES[target]}', 'matched', 'a reason')"
    )


def test_a_graph_walks_from_a_file_to_its_readers_and_their_waits(
    graph: database.Connection,
) -> None:
    """Edges join nodes, and the subtype rows and facts join to them."""
    rows = graph.execute(
        "SELECT n.key, r.kind, w.cause FROM edges e"
        " JOIN nodes n ON n.id = e.target_id JOIN edge_reads r ON r.edge_id = e.id"
        " JOIN edges back ON back.target_id = e.target_id AND back.type = 'waited_for'"
        " JOIN edge_waits w ON w.edge_id = back.id"
        " JOIN files f ON f.node_id = e.source_id JOIN paths p ON p.id = f.path_id"
        " WHERE p.path = 'a.c'"
    ).fetchall()
    assert rows == [("compile:app::@1:source:a.c", "explicit", "data")]


def test_an_edge_between_the_right_node_types_is_taken(graph: database.Connection) -> None:
    """``defined_in`` joins both an action and a target to a file, and ``uses`` a resource."""
    graph.execute(edge("defined_in", 4, 2))
    graph.execute(edge("defined_in", 1, 2))
    graph.execute(edge("uses", 5, 6))
    assert graph.execute("SELECT count(*) FROM edges").fetchone() == (8,)


def test_a_number_is_taken_in_any_spelling(graph: database.Connection) -> None:
    """A BIGINT column stores 2.0 and '7' as integers, and an exit code may be negative."""
    graph.execute("UPDATE commands SET duration_ms = 2.0, start_ms = '7', result = -1")
    graph.execute(
        "UPDATE command_host_load SET memory_used_before_kib = 3, load_average_after = '1.5'"
    )
    row = graph.execute("SELECT duration_ms, start_ms, result FROM commands").fetchone()
    assert row == (2, 7, -1)
    row = graph.execute(
        "SELECT memory_used_before_kib, load_average_after FROM command_host_load"
    ).fetchone()
    assert row == (3.0, 1.5)


def test_a_value_beyond_32_bits_is_kept(graph: database.Connection) -> None:
    """A column of a value is BIGINT, since INTEGER has 32 bits on some engines.

    A reference to an id stays INTEGER, as SQLite's row id is.
    """
    graph.execute("UPDATE command_outputs SET size_bytes = 5000000000")
    assert graph.execute("SELECT size_bytes FROM command_outputs").fetchone() == (5_000_000_000,)
    rows = graph.execute(
        "SELECT name, type FROM pragma_table_info('commands')"
        " WHERE name IN ('start_ms', 'duration_ms', 'session_id') ORDER BY cid"
    ).fetchall()
    assert rows == [("session_id", "INTEGER"), ("start_ms", "BIGINT"), ("duration_ms", "BIGINT")]


FOREIGN_KEY = "FOREIGN KEY constraint failed"

LOOKUP_VALUES = [
    pytest.param(
        "INSERT INTO sessions (kind, operation, start_ms, duration_ms)"
        " VALUES ('deploy', 'k1/deploy/d1', 0, 0)",
        FOREIGN_KEY,
        id="lookup-sessions.kind",
    ),
    pytest.param("UPDATE commands SET role = 'compiler'", FOREIGN_KEY, id="lookup-commands.role"),
    pytest.param("UPDATE target_facts SET type = 'STATIC'", FOREIGN_KEY, id="lookup-target_type"),
    pytest.param("UPDATE target_edges SET kind = 'uses'", FOREIGN_KEY, id="lookup-target_edge"),
    pytest.param(
        "INSERT INTO paths (root, path) VALUES ('home', 'a.c')", FOREIGN_KEY, id="lookup-root"
    ),
    pytest.param(
        "INSERT INTO nodes (type, key) VALUES ('edge', 'edge:1')", FOREIGN_KEY, id="lookup-node"
    ),
    pytest.param("UPDATE actions SET outcome = 'skipped'", FOREIGN_KEY, id="lookup-outcome"),
    pytest.param("UPDATE edge_reads SET kind = 'guessed'", FOREIGN_KEY, id="lookup-read_kind"),
    pytest.param("UPDATE edge_waits SET cause = 'luck'", FOREIGN_KEY, id="lookup-wait_cause"),
    pytest.param(
        "INSERT INTO warnings (source, text) VALUES ('linter', 'x')",
        FOREIGN_KEY,
        id="lookup-warning_source",
    ),
]
"""Writes of a value the lookup of the column does not list."""

MISSING_ROWS = [
    pytest.param(
        "UPDATE commands SET working_dir_path_id = 99", FOREIGN_KEY, id="missing-working_dir"
    ),
    pytest.param("UPDATE commands SET session_id = 99", FOREIGN_KEY, id="missing-session"),
    pytest.param("UPDATE commands SET action_id = 2", FOREIGN_KEY, id="missing-action"),
    pytest.param(
        "INSERT INTO frames (backtrace_id, position, path_id) VALUES (99, 0, 1)",
        FOREIGN_KEY,
        id="missing-backtrace",
    ),
    pytest.param(
        "UPDATE target_edges SET dependency_fact_id = 99 WHERE fragment IS NULL",
        FOREIGN_KEY,
        id="missing-dependency",
    ),
    pytest.param(
        "INSERT INTO test_args (test_id, position, arg) VALUES (99, 0, 'x')",
        FOREIGN_KEY,
        id="missing-test",
    ),
    pytest.param("UPDATE nodes SET plugin_id = 9 WHERE id = 6", FOREIGN_KEY, id="missing-plugin"),
    pytest.param(
        "UPDATE edges SET reason_backtrace_id = 9 WHERE id = 1",
        FOREIGN_KEY,
        id="missing-reason_backtrace",
    ),
    pytest.param(
        "UPDATE edge_facts SET command_id = 9 WHERE fact_type = 'command'",
        FOREIGN_KEY,
        id="missing-fact",
    ),
]
"""Writes of a reference to a row that is not there. Node 2 is a file, so no action has id 2."""

NODE_AND_EDGE_TYPES = [
    pytest.param(
        "INSERT INTO actions (node_id, kind, session_id) VALUES (2, 'compile', 1)",
        FOREIGN_KEY,
        id="subtype-action-on-file",
    ),
    pytest.param(
        "INSERT INTO files (node_id, path_id, generated) VALUES (1, 4, 0)",
        FOREIGN_KEY,
        id="subtype-file-on-action",
    ),
    pytest.param(
        "INSERT INTO targets (node_id, target_fact_id) VALUES (6, 2)",
        FOREIGN_KEY,
        id="subtype-target-on-resource",
    ),
    pytest.param(
        "INSERT INTO resources (node_id, name) VALUES (4, 'other')",
        FOREIGN_KEY,
        id="subtype-resource-on-target",
    ),
    pytest.param(
        "INSERT INTO edge_reads (edge_id, kind) VALUES (2, 'explicit')",
        FOREIGN_KEY,
        id="read-kind-on-writes-edge",
    ),
    pytest.param(
        "INSERT INTO edge_waits (edge_id, cause) VALUES (1, 'data')",
        FOREIGN_KEY,
        id="wait-cause-on-reads-edge",
    ),
    pytest.param(
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text) VALUES ('reads', 1, 'file', 5, 'action', 'measured', 'x')",
        FOREIGN_KEY,
        id="edge-end-of-another-type",
    ),
    pytest.param(edge("reads", 1, 2), FOREIGN_KEY, id="edge-reads-action-to-file"),
    pytest.param(edge("writes", 3, 1), FOREIGN_KEY, id="edge-writes-file-to-action"),
    pytest.param(edge("belongs_to", 4, 1), FOREIGN_KEY, id="edge-belongs_to-target-to-action"),
    pytest.param(edge("uses", 1, 4), FOREIGN_KEY, id="edge-uses-action-to-target"),
    pytest.param(edge("defined_in", 2, 3), FOREIGN_KEY, id="edge-defined_in-file-to-file"),
]
"""Writes that join a node or an edge to a row of the wrong type.

The type sits in each subtype row and on both ends of each edge, so the
foreign keys to ``(id, type)`` and to ``edge_ends`` check it.
"""


def number_cases(table: str, column: str, type_: str, least: int | None) -> list[object]:
    """Writes of values a column of ``type_`` must refuse, and of the number below ``least``.

    Every column refuses text and a blob, and a BIGINT column refuses a fraction too.
    """
    values = {"text": "'abc'", "blob": "X'00'"}
    if type_ == "BIGINT":
        values["fraction"] = "1.5"
    if least is not None:
        values["below"] = str(least - 1)
    return [
        pytest.param(
            f"UPDATE {table} SET {column} = {value}",
            f"CHECK constraint failed: {column} = CAST({column} AS {type_})",
            id=f"number-{table}.{column}-{name}",
        )
        for name, value in values.items()
    ]


NUMBERS = [
    case
    for table, column, type_, least in [
        ("meta", "created_ms", "BIGINT", 0),
        ("sessions", "start_ms", "BIGINT", 0),
        ("commands", "duration_ms", "BIGINT", 0),
        ("commands", "result", "BIGINT", None),
        ("command_outputs", "size_bytes", "BIGINT", 0),
        ("command_metrics", "max_rss_kib", "BIGINT", 0),
        ("hosts", "logical_cpus", "BIGINT", 1),
        ("frames", "line", "BIGINT", 1),
        ("command_args", "position", "BIGINT", 0),
        ("plugins", "elapsed_ms", "BIGINT", 0),
        ("resources", "capacity", "BIGINT", 1),
        ("action_phases", "duration_ms", "BIGINT", 0),
        ("command_host_load", "memory_used_before_kib", "REAL", 0),
        ("command_host_load", "memory_used_after_kib", "REAL", 0),
        ("command_host_load", "load_average_before", "REAL", 0),
        ("command_host_load", "load_average_after", "REAL", 0),
    ]
    for case in number_cases(table, column, type_, least)
]
"""Writes of a value that is no number of its column's type, or is out of range.

The tables are not STRICT, so without the CHECK a column of a number would keep
text, blobs and fractions, and text compares greater than any number.
"""

RULES = [
    pytest.param(
        "INSERT INTO origins (name, description) VALUES ('guessed', '')",
        "CHECK constraint failed: description <> ''",
        id="lookup-description-empty",
    ),
    pytest.param(
        "INSERT INTO meta (id, schema_version, longpole_version, created_ms) VALUES (2, 1, 'x', 0)",
        "CHECK constraint failed: id = 1",
        id="meta-second-row",
    ),
    pytest.param(
        "UPDATE meta SET build = '2026-12-20_19-46-45.103'",
        "CHECK constraint failed: (build IS NULL) = (key IS NULL)",
        id="meta-build-without-key",
    ),
    pytest.param(
        "INSERT INTO paths (root, path) VALUES ('external', 'usr/x.h')",
        "CHECK constraint failed: (root = 'external') = (path LIKE '/%')",
        id="path-external-relative",
    ),
    pytest.param(
        "INSERT INTO paths (root, path) VALUES ('source', '/w/src/a.c')",
        "CHECK constraint failed: (root = 'external') = (path LIKE '/%')",
        id="path-source-absolute",
    ),
    pytest.param(
        "INSERT INTO root_spellings (root, position, spelling) VALUES ('external', 5, '/usr')",
        "CHECK constraint failed: root <> 'external'",
        id="root-spelling-external",
    ),
    pytest.param(
        "INSERT INTO root_spellings (root, position, spelling) VALUES ('source', 5, 'w/src')",
        "CHECK constraint failed: spelling LIKE '/%'",
        id="root-spelling-relative",
    ),
    pytest.param(
        "INSERT INTO target_edges (kind, target_fact_id) VALUES ('depends', 1)",
        "CHECK constraint failed: dependency_fact_id IS NOT NULL OR fragment IS NOT NULL",
        id="target-edge-to-nothing",
    ),
    pytest.param(
        "UPDATE target_facts SET imported = 2",
        "CHECK constraint failed: imported IN (0, 1)",
        id="flag-imported-2",
    ),
    pytest.param(
        "UPDATE target_sources SET generated = 0.5",
        "CHECK constraint failed: generated IN (0, 1)",
        id="flag-generated-fraction",
    ),
    pytest.param(
        "UPDATE files SET generated = 2",
        "CHECK constraint failed: generated IN (0, 1)",
        id="flag-file-generated-2",
    ),
    pytest.param(
        "UPDATE commands SET config = ''",
        "CHECK constraint failed: config <> ''",
        id="command-config-empty",
    ),
    pytest.param(
        "UPDATE tests SET config = ''",
        "CHECK constraint failed: config <> ''",
        id="test-config-empty",
    ),
    pytest.param(
        "INSERT INTO actions (node_id, node_type, kind, session_id)"
        " VALUES (2, 'file', 'compile', 1)",
        "CHECK constraint failed: node_type = 'action'",
        id="subtype-claims-another-type",
    ),
    pytest.param(
        "UPDATE actions SET passed = 1 WHERE kind = 'compile'",
        "CHECK constraint failed: kind = 'test' OR",
        id="action-passed-not-a-test",
    ),
    pytest.param(
        "UPDATE actions SET test_id = 1 WHERE kind = 'link'",
        "CHECK constraint failed: kind = 'test' OR",
        id="action-test-not-a-test",
    ),
    pytest.param(
        "UPDATE edges SET plugin_id = 1 WHERE type = 'waited_for'",
        "CHECK constraint failed: type <> 'waited_for' OR",
        id="wait-by-plugin",
    ),
    pytest.param(
        "UPDATE edges SET origin = 'measured' WHERE type = 'waited_for'",
        "CHECK constraint failed: type <> 'waited_for' OR",
        id="wait-measured",
    ),
    pytest.param(
        "UPDATE edges SET source_id = 1 WHERE type = 'waited_for'",
        "CHECK constraint failed: source_id <> target_id",
        id="edge-loop",
    ),
    pytest.param(
        "UPDATE edges SET reason_text = '' WHERE id = 1",
        "CHECK constraint failed: reason_text <> ''",
        id="edge-reason-empty",
    ),
    pytest.param(
        "INSERT INTO edge_facts (edge_id, position, fact_type) VALUES (2, 5, 'command')",
        "CHECK constraint failed: (fact_type = 'command') = (command_id IS NOT NULL)",
        id="edge-fact-without-its-fact",
    ),
    pytest.param(
        "INSERT INTO edge_facts (edge_id, position, fact_type, command_id, target_fact_id)"
        " VALUES (2, 5, 'command', 1, 1)",
        "CHECK constraint failed: (fact_type = 'target') = (target_fact_id IS NOT NULL)",
        id="edge-fact-with-a-target-too",
    ),
    pytest.param(
        "INSERT INTO edge_facts (edge_id, position, fact_type, test_id, session_id)"
        " VALUES (2, 5, 'session', 1, 1)",
        "CHECK constraint failed: (fact_type = 'test') = (test_id IS NOT NULL)",
        id="edge-fact-with-a-test-too",
    ),
    pytest.param(
        "INSERT INTO ext (node_id, edge_id, plugin_id, data) VALUES (2, 1, 1, '{}')",
        "CHECK constraint failed: (node_id IS NULL) <> (edge_id IS NULL)",
        id="ext-on-node-and-edge",
    ),
    pytest.param(
        "INSERT INTO ext (plugin_id, data) VALUES (1, '{}')",
        "CHECK constraint failed: (node_id IS NULL) <> (edge_id IS NULL)",
        id="ext-on-nothing",
    ),
    pytest.param(
        "INSERT INTO ext (edge_id, plugin_id, data) VALUES (1, 1, '[1, 2]')",
        "CHECK constraint failed: data LIKE '{%}'",
        id="ext-not-an-object",
    ),
    pytest.param(
        "UPDATE plugins SET message = 'it broke'",
        "CHECK constraint failed: (status = 'ok') = (message IS NULL)",
        id="plugin-ok-with-message",
    ),
    pytest.param(
        "UPDATE plugins SET status = 'failed'",
        "CHECK constraint failed: (status = 'ok') = (message IS NULL)",
        id="plugin-failed-without-message",
    ),
    pytest.param(
        "UPDATE plugins SET status = 'failed', message = ''",
        "CHECK constraint failed: message <> ''",
        id="plugin-message-empty",
    ),
    pytest.param(
        "INSERT INTO warnings (source, text) VALUES ('plugin', 'whose?')",
        "CHECK constraint failed: (source = 'plugin') = (plugin_id IS NOT NULL)",
        id="warning-plugin-without-plugin",
    ),
    pytest.param(
        "INSERT INTO warnings (source, plugin_id, text) VALUES ('graph', 1, 'not a plugin')",
        "CHECK constraint failed: (source = 'plugin') = (plugin_id IS NOT NULL)",
        id="warning-graph-with-plugin",
    ),
    pytest.param(
        "INSERT INTO warnings (source, text) VALUES ('capture', 'of which session?')",
        "CHECK constraint failed: source <> 'capture' OR session_id IS NOT NULL",
        id="warning-capture-without-session",
    ),
    pytest.param(
        "INSERT INTO warnings (source, text) VALUES ('store', '')",
        "CHECK constraint failed: text <> ''",
        id="warning-text-empty",
    ),
]
"""Writes that break a rule of one row, which a CHECK states."""

DUPLICATES = [
    pytest.param(
        "INSERT INTO commands (key, session_id, role, working_dir_path_id, start_ms, duration_ms)"
        " VALUES ('build:0', 1, 'link', 1, 0, 0)",
        "UNIQUE constraint failed: commands.key",
        id="command-key",
    ),
    pytest.param(
        "INSERT INTO sessions (kind, operation, start_ms, duration_ms)"
        " VALUES ('build', 'k1/build/b2', 0, 0)",
        "UNIQUE constraint failed: sessions.kind",
        id="session-kind",
    ),
    pytest.param(
        "INSERT INTO paths (root, path) VALUES ('source', 'a.c')",
        "UNIQUE constraint failed: paths.root, paths.path",
        id="path",
    ),
    pytest.param(
        "INSERT INTO root_spellings (root, position, spelling) VALUES ('build', 2, '/w/build')",
        "UNIQUE constraint failed: root_spellings.root, root_spellings.spelling",
        id="root-spelling",
    ),
    pytest.param(
        "INSERT INTO target_facts (fileapi_id, name, type, imported)"
        " VALUES ('app::@1', 'app2', 'EXECUTABLE', 0)",
        "UNIQUE constraint failed: target_facts.fileapi_id",
        id="target-fileapi-id",
    ),
    pytest.param(
        "INSERT INTO command_outputs (command_id, position, path_id, size_bytes)"
        " VALUES (1, 0, 4, 0)",
        "UNIQUE constraint failed: command_outputs.command_id, command_outputs.position",
        id="list-position",
    ),
    pytest.param(
        "INSERT INTO command_extra (command_id, name, value_json)"
        " VALUES (1, 'interruptSignal', '9')",
        "UNIQUE constraint failed: command_extra.command_id, command_extra.name",
        id="command-extra-name",
    ),
    pytest.param(
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text) VALUES ('writes', 1, 'action', 3, 'file', 'matched', 'again')",
        "UNIQUE constraint failed: edges.type, edges.source_id, edges.target_id",
        id="edge",
    ),
    pytest.param(
        "INSERT INTO nodes (type, key) VALUES ('file', 'file:build:a.o')",
        "UNIQUE constraint failed: nodes.key",
        id="node-key",
    ),
    pytest.param(
        "INSERT INTO nodes (id, type, key) VALUES (7, 'file', 'file:build:a.o.2');"
        " INSERT INTO files (node_id, path_id, generated) VALUES (7, 3, 1)",
        "UNIQUE constraint failed: files.path_id",
        id="file-path",
    ),
    pytest.param(
        "INSERT INTO action_phases (action_id, phase, duration_ms) VALUES (5, 'queued', 30)",
        "UNIQUE constraint failed: action_phases.action_id, action_phases.phase",
        id="action-phase",
    ),
    pytest.param(
        "INSERT INTO plugins (name, version, status, elapsed_ms) VALUES ('probe', '2', 'ok', 0)",
        "UNIQUE constraint failed: plugins.name",
        id="plugin-name",
    ),
    pytest.param(
        "INSERT INTO ext (node_id, plugin_id, data) VALUES (1, 1, '{}')",
        "UNIQUE constraint failed: ext.node_id, ext.plugin_id",
        id="ext-of-a-plugin-on-a-node",
    ),
]
"""Writes of a second copy of what the report holds once."""


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [*LOOKUP_VALUES, *MISSING_ROWS, *NODE_AND_EDGE_TYPES, *NUMBERS, *RULES, *DUPLICATES],
)
def test_a_write_that_breaks_the_schema_is_refused(
    graph: database.Connection, sql: str, constraint: str
) -> None:
    """Each write breaks one constraint, and the message of SQLite names it.

    A foreign key failure names no constraint, so each foreign key case can
    break only one.
    """
    with pytest.raises(database.IntegrityError, match=re.escape(constraint)):
        graph.executescript(sql)
