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


@pytest.mark.parametrize("sql", ["VACUUM INTO 'copy.db'", "ATTACH 'copy.db' AS copy"])
def test_a_read_only_report_creates_no_other_file(
    report: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """Both need a second database on the connection, and a read-only one may attach none."""
    monkeypatch.chdir(tmp_path)
    conn = database.open_read_only(report)
    with pytest.raises(Exception, match="too many attached databases"):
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


@pytest.fixture
def facts(conn: database.Connection) -> database.Connection:
    """A report with one valid row in each fact table, ids starting at 1."""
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
        INSERT INTO command_extra VALUES (1, 'interruptSignal', '2');
        INSERT INTO backtraces DEFAULT VALUES;
        INSERT INTO frames (backtrace_id, position, path_id, line, command)
            VALUES (1, 0, 2, 3, 'add_executable');
        INSERT INTO target_facts (fileapi_id, name, type, imported, defined_at_backtrace_id)
            VALUES ('app::@1', 'app', 'EXECUTABLE', 0, 1),
                   ('m::@1', 'm', 'UNKNOWN_LIBRARY', 1, NULL);
        INSERT INTO target_labels VALUES (1, 0, 'tool');
        INSERT INTO target_sources VALUES (1, 0, 2, 0, 'C');
        INSERT INTO target_artifacts VALUES (1, 0, 3);
        INSERT INTO target_edges (kind, target_fact_id, dependency_fact_id, fragment, backtrace_id)
            VALUES ('links', 1, 2, NULL, 1), ('links', 1, NULL, '-lm', NULL);
        INSERT INTO tests (name, config, program_path_id, defined_at_backtrace_id)
            VALUES ('runs', NULL, 3, 1);
        INSERT INTO test_args VALUES (1, 0, '/w/build/app');
        INSERT INTO test_properties VALUES (1, 'TIMEOUT', '30');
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


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO sessions (kind, operation, start_ms, duration_ms)"
        " VALUES ('deploy', 'k1/deploy/d1', 0, 0)",
        "UPDATE commands SET role = 'compiler'",
        "UPDATE target_facts SET type = 'STATIC'",
        "UPDATE target_edges SET kind = 'uses'",
        "INSERT INTO paths (root, path) VALUES ('home', 'a.c')",
    ],
)
def test_a_value_the_lookup_does_not_list_is_refused(facts: database.Connection, sql: str) -> None:
    """An unknown role, session kind or target type stops the writer instead of passing silently."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        facts.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE commands SET working_dir_path_id = 99",
        "UPDATE commands SET session_id = 99",
        "INSERT INTO frames (backtrace_id, position, path_id) VALUES (99, 0, 1)",
        "UPDATE target_edges SET dependency_fact_id = 99 WHERE fragment IS NULL",
        "INSERT INTO test_args VALUES (99, 0, 'x')",
    ],
)
def test_a_reference_to_a_missing_row_is_refused(facts: database.Connection, sql: str) -> None:
    """A fact never points at a path, session, backtrace, target or test that is not there."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        facts.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sessions SET duration_ms = -1",
        "UPDATE commands SET duration_ms = -1",
        "UPDATE commands SET start_ms = -1",
        "UPDATE command_outputs SET size_bytes = -1",
        "UPDATE command_metrics SET user_time_us = -1",
        "UPDATE command_host_load SET load_average_after = -0.5",
        "UPDATE hosts SET logical_cpus = 0",
        "UPDATE frames SET line = 0",
        "UPDATE command_args SET position = -1 WHERE position = 1",
    ],
)
def test_a_negative_amount_is_refused(facts: database.Connection, sql: str) -> None:
    """Times, sizes, counts and positions cannot go below their least value."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        facts.execute(sql)


@pytest.mark.parametrize(
    ("root", "path"),
    [("external", "usr/x.h"), ("source", "/w/src/a.c"), ("build", "/w/build/a.o")],
)
def test_only_an_external_path_is_absolute(
    facts: database.Connection, root: str, path: str
) -> None:
    """A path in a tree is relative to its root, so the report does not depend on where it was."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        facts.execute("INSERT INTO paths (root, path) VALUES (?, ?)", (root, path))


@pytest.mark.parametrize(("root", "spelling"), [("external", "/usr"), ("source", "w/src")])
def test_a_root_spelling_is_an_absolute_path_of_a_tree(
    facts: database.Connection, root: str, spelling: str
) -> None:
    """External paths have no root to spell."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        facts.execute(
            "INSERT INTO root_spellings (root, position, spelling) VALUES (?, 5, ?)",
            (root, spelling),
        )


def test_a_target_edge_needs_a_dependency_or_a_fragment(facts: database.Connection) -> None:
    """An edge to nothing says nothing."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        facts.execute("INSERT INTO target_edges (kind, target_fact_id) VALUES ('depends', 1)")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE target_facts SET imported = 2",
        "UPDATE target_sources SET generated = -1",
        "UPDATE commands SET config = ''",
    ],
)
def test_a_flag_is_0_or_1_and_an_empty_config_is_null(facts: database.Connection, sql: str) -> None:
    """One spelling per value, so a query compares without guessing."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        facts.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO commands (key, session_id, role, working_dir_path_id, start_ms, duration_ms)"
        " VALUES ('build:0', 1, 'link', 1, 0, 0)",
        "INSERT INTO sessions (kind, operation, start_ms, duration_ms)"
        " VALUES ('build', 'k1/build/b2', 0, 0)",
        "INSERT INTO paths (root, path) VALUES ('source', 'a.c')",
        "INSERT INTO root_spellings (root, position, spelling) VALUES ('build', 2, '/w/build')",
        "INSERT INTO target_facts (fileapi_id, name, type, imported)"
        " VALUES ('app::@1', 'app2', 'EXECUTABLE', 0)",
        "INSERT INTO tests (name, config) VALUES ('runs', 'Debug'), ('runs', 'Debug')",
        "INSERT INTO command_outputs VALUES (1, 0, 4, 0)",
        "INSERT INTO command_extra VALUES (1, 'interruptSignal', '9')",
    ],
)
def test_a_duplicate_is_refused(facts: database.Connection, sql: str) -> None:
    """A command key, a session kind, a path, a target id and a test are each there once."""
    with pytest.raises(database.IntegrityError, match="UNIQUE"):
        facts.execute(sql)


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
        INSERT INTO action_phases VALUES (5, 'queued', 20);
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


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO actions (node_id, kind, session_id) VALUES (2, 'compile', 1)",
        "INSERT INTO files (node_id, path_id, generated) VALUES (1, 4, 0)",
        "INSERT INTO targets (node_id, target_fact_id) VALUES (6, 2)",
        "INSERT INTO resources (node_id, name) VALUES (4, 'other')",
        "UPDATE commands SET action_id = 2",
    ],
)
def test_a_subtype_row_on_a_node_of_another_type_is_refused(
    graph: database.Connection, sql: str
) -> None:
    """The node type sits in each subtype row, so the foreign key to (id, type) checks it."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        graph.execute(sql)


def test_a_subtype_row_cannot_claim_another_type(graph: database.Connection) -> None:
    """The fixed type column of a subtype holds its own type and nothing else."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        graph.execute(
            "INSERT INTO actions (node_id, node_type, kind, session_id)"
            " VALUES (2, 'file', 'compile', 1)"
        )


def add_edge(conn: database.Connection, type_: str, source: int, target: int) -> None:
    """Insert a core edge, with the end types taken from the nodes as a writer does."""
    conn.execute(
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text) SELECT ?, s.id, s.type, t.id, t.type, 'matched', 'a reason'"
        " FROM nodes s, nodes t WHERE s.id = ? AND t.id = ?",
        (type_, source, target),
    )


@pytest.mark.parametrize(
    ("type_", "source", "target"),
    [("reads", 1, 2), ("writes", 3, 1), ("belongs_to", 4, 1), ("uses", 1, 4), ("defined_in", 2, 3)],
)
def test_an_edge_between_the_wrong_node_types_is_refused(
    graph: database.Connection, type_: str, source: int, target: int
) -> None:
    """``edge_ends`` lists which node types each edge type joins."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        add_edge(graph, type_, source, target)


def test_an_edge_between_the_right_node_types_is_taken(graph: database.Connection) -> None:
    """``defined_in`` joins both an action and a target to a file, and ``uses`` a resource."""
    add_edge(graph, "defined_in", 4, 2)
    add_edge(graph, "defined_in", 1, 2)
    add_edge(graph, "uses", 5, 6)
    assert graph.execute("SELECT count(*) FROM edges").fetchone() == (8,)


def test_an_edge_cannot_lie_about_the_type_of_its_ends(graph: database.Connection) -> None:
    """The copied end type must be the type of the node, or the foreign key to nodes fails."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        graph.execute(
            "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
            " reason_text) VALUES ('reads', 1, 'file', 5, 'action', 'measured', 'x')"
        )


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text) VALUES ('writes', 1, 'action', 3, 'file', 'matched', 'again')",
        "INSERT INTO nodes (type, key) VALUES ('file', 'file:build:a.o')",
        "INSERT INTO files (node_id, path_id, generated) VALUES (2, 3, 0)",
        "INSERT INTO action_phases VALUES (5, 'queued', 30)",
        "INSERT INTO plugins (name, version, status, elapsed_ms) VALUES ('probe', '2', 'ok', 0)",
        "INSERT INTO ext (node_id, plugin_id, data) VALUES (1, 1, '{}')",
    ],
)
def test_a_second_copy_of_a_graph_element_is_refused(graph: database.Connection, sql: str) -> None:
    """One edge per type and ends, one node per key and file, one phase name per action."""
    with pytest.raises(database.IntegrityError, match="UNIQUE"):
        graph.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO edge_reads (edge_id, kind) VALUES (2, 'explicit')",
        "INSERT INTO edge_waits (edge_id, cause) VALUES (1, 'data')",
    ],
)
def test_a_side_table_takes_only_edges_of_its_type(graph: database.Connection, sql: str) -> None:
    """A read kind goes on a reads edge, a wait cause on a waited_for edge."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        graph.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE edges SET plugin_id = 1 WHERE type = 'waited_for'",
        "UPDATE edges SET origin = 'measured' WHERE type = 'waited_for'",
        "UPDATE edges SET source_id = 1 WHERE type = 'waited_for'",
        "UPDATE edges SET reason_text = '' WHERE id = 1",
    ],
)
def test_waits_come_only_from_the_schedule_and_an_edge_joins_two_nodes(
    graph: database.Connection, sql: str
) -> None:
    """A plugin cannot add a wait, a wait is modeled, and no node waits for itself."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        graph.execute(sql)


@pytest.mark.parametrize(
    ("fact_type", "references"),
    [
        ("command", "NULL, 1, NULL, NULL, NULL"),
        ("command", "1, 1, NULL, NULL, NULL"),
        ("session", "NULL, NULL, NULL, NULL, NULL"),
        ("test", "NULL, NULL, 1, NULL, NULL"),
    ],
)
def test_an_edge_fact_points_at_one_fact_of_its_type(
    graph: database.Connection, fact_type: str, references: str
) -> None:
    """Exactly the column the fact type names is set: not another, not two, not none."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        graph.execute(
            "INSERT INTO edge_facts (edge_id, position, fact_type, command_id, target_fact_id,"
            f" target_edge_id, test_id, session_id) VALUES (2, 5, ?, {references})",
            (fact_type,),
        )


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE resources SET capacity = 0",
        "UPDATE actions SET passed = 1 WHERE kind = 'compile'",
        "UPDATE actions SET test_id = 1 WHERE kind = 'link'",
        "UPDATE action_phases SET duration_ms = -1",
        "UPDATE files SET generated = 2",
    ],
)
def test_an_action_attribute_out_of_range_is_refused(graph: database.Connection, sql: str) -> None:
    """A capacity is at least 1, and only a test action has a test and a result."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        graph.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO ext (node_id, edge_id, plugin_id, data) VALUES (2, 1, 1, '{}')",
        "INSERT INTO ext (node_id, edge_id, plugin_id, data) VALUES (NULL, NULL, 1, '{}')",
        "INSERT INTO ext (edge_id, plugin_id, data) VALUES (1, 1, '[1, 2]')",
    ],
)
def test_ext_is_one_json_object_on_one_node_or_edge(graph: database.Connection, sql: str) -> None:
    """An entry belongs to a node or an edge, never both or neither."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        graph.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE plugins SET message = 'it broke'",
        "UPDATE plugins SET status = 'failed'",
        "UPDATE plugins SET elapsed_ms = -1",
        "INSERT INTO warnings (source, text) VALUES ('plugin', 'whose?')",
        "INSERT INTO warnings (source, plugin_id, text) VALUES ('graph', 1, 'not a plugin')",
        "INSERT INTO warnings (source, text) VALUES ('capture', 'of which session?')",
        "INSERT INTO warnings (source, text) VALUES ('store', '')",
    ],
)
def test_plugin_statuses_and_warnings_say_whose_they_are(
    graph: database.Connection, sql: str
) -> None:
    """A failed plugin says why, and a warning names its plugin or session when it has one."""
    with pytest.raises(database.IntegrityError, match="CHECK"):
        graph.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE nodes SET type = 'edge' WHERE id = 6",
        "UPDATE nodes SET plugin_id = 9 WHERE id = 6",
        "UPDATE edges SET reason_backtrace_id = 9 WHERE id = 1",
        "UPDATE actions SET outcome = 'skipped'",
        "UPDATE edge_reads SET kind = 'guessed'",
        "UPDATE edge_waits SET cause = 'luck'",
        "UPDATE edge_facts SET command_id = 9 WHERE fact_type = 'command'",
        "INSERT INTO warnings (source, text) VALUES ('linter', 'x')",
    ],
)
def test_a_graph_value_outside_its_lookup_or_reference_is_refused(
    graph: database.Connection, sql: str
) -> None:
    """Node types, authors, outcomes, read kinds, wait causes and facts all resolve."""
    with pytest.raises(database.IntegrityError, match="FOREIGN KEY"):
        graph.execute(sql)
