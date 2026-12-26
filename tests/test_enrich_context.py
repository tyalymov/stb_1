"""What a plugin may read and write through its context; a refused write changes nothing."""

from __future__ import annotations

import math
from collections.abc import Callable, Generator
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.database import Connection, Value
from longpole.errors import PluginError, QueryError
from longpole.paths import PathRoots, RootedPath
from longpole.pipeline import add_plugin_row
from longpole.plugins.api import EnrichContext, Reason
from tests.support.database import built, rows
from tests.support.runs import command, links, listed_test, run_of, target
from tests.support.text import normalize

COMPILE = "compile:a::@1:source:a.c"
TRACE = Path("/store/build/trace-build-1.json")
FACT = ("command:build:1",)


@pytest.fixture
def conn(tmp_path: Path) -> Generator[Connection]:
    """A report after the core, with the plugins ``acme`` and ``other`` in ``plugins``.

    The build compiled ``a.c`` and linked ``liba.a`` for target ``a``; ``a``
    links ``b``; the wrappers ``build:0`` and ``configure:1`` have no action;
    the test ``t`` is listed twice, for two configurations, ``u`` once, and ``v``
    twice, from two directories.
    """
    run = run_of(
        command("configure:1", "configure", session="configure"),
        command("build:0", "cmakeBuild", start=0, duration=100),
        command("build:1", "compile", start=1, target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        targets=[
            target("a::@1", "a", artifacts=("liba.a",), generated=("gen.c",)),
            target("b::@1", "b"),
        ],
        edges=[links("a::@1", "b::@1")],
        tests=[
            listed_test("t"),
            replace(listed_test("t"), config="Debug"),
            listed_test("u"),
            listed_test("v", "a/v"),
            listed_test("v", "b/v"),
        ],
    )
    with built(tmp_path, run) as db:
        add_plugin_row(db, "acme", "1")
        add_plugin_row(db, "other", "1")
        yield db


def _context(conn: Connection, plugin_id: str = "acme") -> EnrichContext:
    return EnrichContext(
        plugin_id,
        conn,
        roots=PathRoots(source=("/s",), build=("/b",), resolve=False),
        traces={"build:1": TRACE},
    )


def _node(conn: Connection, key: str) -> int:
    (found,) = rows(conn, f"SELECT id FROM nodes WHERE key = '{key}'")
    return int(str(found[0]))


def _one(conn: Connection, sql: str) -> tuple[Value, ...]:
    (found,) = rows(conn, sql)
    return found


def test_reads_any_query_with_parameters_and_knows_roots_traces_and_its_id(
    conn: Connection,
) -> None:
    """``rows`` binds parameters; ``trace`` is ``None`` for a command without one."""
    ctx = _context(conn)
    assert ctx.rows("SELECT key FROM commands WHERE role = ?", "compile") == [("build:1",)]
    assert ctx.trace("build:1") == TRACE
    assert ctx.trace("build:2") is None
    assert ctx.roots.rooted("/b/a.o") == RootedPath(root="build", path="a.o")
    assert ctx.plugin_id == "acme"


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM nodes",
        "UPDATE actions SET outcome = 'failed'",
        "INSERT INTO warnings (source, text) VALUES ('graph', 'x')",
        "COMMIT",
        "BEGIN",
        "SAVEPOINT s",
        "RELEASE s",
        "ROLLBACK",
        "PRAGMA foreign_keys = OFF",
        "SELECT 1; DELETE FROM nodes",
    ],
)
def test_rows_refuses_what_would_write_or_touch_the_transaction(conn: Connection, sql: str) -> None:
    """The statement is refused before it runs, so the report is as it was."""
    before = list(conn.iterdump())
    with pytest.raises(QueryError):
        _context(conn).rows(sql)
    assert list(conn.iterdump()) == before
    assert not conn.in_transaction


def test_a_context_needs_the_row_of_its_plugin(conn: Connection) -> None:
    """The pipeline writes the ``plugins`` row first; the authors point at it."""
    with pytest.raises(ValueError, match="no plugins row for ghost"):
        _context(conn, "ghost")


def test_a_context_never_writes_as_another_plugin(conn: Connection) -> None:
    """``plugin_id`` cannot be set, so the author of every write stays the plugin's row."""
    ctx = _context(conn)
    with pytest.raises(AttributeError):
        ctx.plugin_id = "other"  # pyright: ignore[reportAttributeAccessIssue]
    node = ctx.add_resource("pool")
    assert _one(
        conn,
        f"SELECT p.name FROM nodes n JOIN plugins p ON p.id = n.plugin_id WHERE n.id = {node}",
    ) == ("acme",)


def test_add_action_takes_commands_no_action_has_and_records_its_author(
    conn: Connection,
) -> None:
    """The node, its ``actions`` row in the commands' session, and ``commands.action_id``."""
    ctx = _context(conn)
    node = ctx.add_action("custom:wrapped", "custom", ["build:0"])
    assert _one(
        conn,
        "SELECT n.type, n.key, p.name, a.kind, s.kind, a.outcome, a.placement FROM nodes n"
        " JOIN plugins p ON p.id = n.plugin_id JOIN actions a ON a.node_id = n.id"
        f" JOIN sessions s ON s.id = a.session_id WHERE n.id = {node}",
    ) == ("action", "custom:wrapped", "acme", "custom", "build", "executed", "local")
    assert rows(conn, f"SELECT key FROM commands WHERE action_id = {node}") == [("build:0",)]


def test_add_resource_writes_the_node_and_its_row(conn: Connection) -> None:
    """The key is ``resource:<name>``; the capacity may be unknown."""
    ctx = _context(conn)
    pool = ctx.add_resource("link_pool", 2)
    ctx.add_resource("anything")
    assert rows(
        conn,
        "SELECT n.id, n.key, n.plugin_id IS NOT NULL, r.name, r.capacity FROM nodes n"
        " JOIN resources r ON r.node_id = n.id ORDER BY n.id",
    ) == [
        (pool, "resource:link_pool", 1, "link_pool", 2),
        (pool + 1, "resource:anything", 1, "anything", None),
    ]


def test_file_returns_the_node_the_core_made_and_leaves_its_author(conn: Connection) -> None:
    """``a.o`` already has a node of the core, so nothing is written."""
    before = list(conn.iterdump())
    assert _context(conn).file(RootedPath(root="build", path="a.o")) == _node(
        conn, "file:build:a.o"
    )
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize(
    ("path", "generated", "new_paths"),
    [
        # A header outside both trees: a path the facts never named.
        (RootedPath(root="external", path="/usr/include/stdio.h"), 0, 1),
        # A generated source of target a that no command wrote: named, but with no node.
        (RootedPath(root="build", path="gen.c"), 1, 0),
    ],
)
def test_file_makes_a_node_with_its_path_and_generated_flag(
    conn: Connection, path: RootedPath, generated: int, new_paths: int
) -> None:
    """A new file is the plugin's; its path gets a row unless the facts named it."""
    paths = len(rows(conn, "SELECT id FROM paths"))
    node = _context(conn).file(path)
    assert _one(
        conn,
        "SELECT n.key, p.name, pa.root, pa.path, f.generated FROM nodes n"
        " JOIN plugins p ON p.id = n.plugin_id JOIN files f ON f.node_id = n.id"
        f" JOIN paths pa ON pa.id = f.path_id WHERE n.id = {node}",
    ) == (f"file:{path.root}:{path.path}", "acme", path.root, path.path, generated)
    assert len(rows(conn, "SELECT id FROM paths")) == paths + new_paths
    assert _context(conn).file(path) == node


def test_target_returns_the_node_of_the_core(conn: Connection) -> None:
    """Every target of the File API has a node before the plugins run."""
    assert _context(conn).target("b::@1") == _node(conn, "target:b::@1")


def test_add_edge_writes_a_reads_edge_with_its_kind_facts_and_author(conn: Connection) -> None:
    """A discovered header of the compile, as the clang plugin adds it."""
    ctx = _context(conn)
    header = ctx.file(RootedPath(root="external", path="/usr/include/stdio.h"))
    action = _node(conn, COMPILE)
    reason = Reason(text="build:1 included stdio.h", facts=FACT)
    edge = ctx.add_edge(
        "reads", header, action, origin="measured", reason=reason, kind="discovered"
    )
    assert _one(
        conn,
        "SELECT e.type, e.source_id, e.source_type, e.target_id, e.target_type, e.origin,"
        " e.reason_text, e.reason_backtrace_id, p.name, r.kind FROM edges e"
        " JOIN plugins p ON p.id = e.plugin_id JOIN edge_reads r ON r.edge_id = e.id"
        f" WHERE e.id = {edge}",
    ) == (
        "reads",
        header,
        "file",
        action,
        "action",
        "measured",
        "build:1 included stdio.h",
        None,
        "acme",
        "discovered",
    )
    assert rows(
        conn,
        "SELECT ef.position, ef.fact_type, c.key FROM edge_facts ef"
        f" JOIN commands c ON c.id = ef.command_id WHERE ef.edge_id = {edge}",
    ) == [(0, "command", "build:1")]


def test_every_kind_of_fact_pointer_leads_to_its_row(conn: Connection) -> None:
    """One pointer of each kind, kept in the order given."""
    ctx = _context(conn)
    (target_edge,) = rows(conn, "SELECT id FROM target_edges")
    facts = (
        "session:build",
        "test:u",
        f"target_edge:{target_edge[0]}",
        "target:b::@1",
        "command:build:0",
    )
    action = ctx.add_action("custom:wrapped", "custom", ["build:0"])
    edge = ctx.add_edge(
        "belongs_to",
        action,
        ctx.target("a::@1"),
        origin="matched",
        reason=Reason(text="the wrapper built a", facts=facts),
    )
    assert rows(
        conn,
        "SELECT ef.fact_type, COALESCE(s.kind, t.name, CAST(te.id AS TEXT), tf.fileapi_id,"
        " c.key) FROM edge_facts ef LEFT JOIN sessions s ON s.id = ef.session_id"
        " LEFT JOIN tests t ON t.id = ef.test_id"
        " LEFT JOIN target_edges te ON te.id = ef.target_edge_id"
        " LEFT JOIN target_facts tf ON tf.id = ef.target_fact_id"
        f" LEFT JOIN commands c ON c.id = ef.command_id WHERE ef.edge_id = {edge}"
        " ORDER BY ef.position",
    ) == [(fact.partition(":")[0], fact.partition(":")[2]) for fact in facts]


def test_set_action_sets_what_is_given_and_replaces_the_phases(conn: Connection) -> None:
    """The second call keeps the outcome and gives the action one phase."""
    ctx = _context(conn)
    action = _node(conn, COMPILE)
    ctx.set_action(action, outcome="cache_hit", phases={"queued": 3, "running": 40})
    ctx.set_action(action, placement="remote", phases={"transferring": 5})
    assert _one(conn, f"SELECT outcome, placement FROM actions WHERE node_id = {action}") == (
        "cache_hit",
        "remote",
    )
    phases = f"SELECT phase, duration_ms FROM action_phases WHERE action_id = {action}"
    assert rows(conn, phases) == [("transferring", 5)]


def test_notes_are_set_and_cleared_on_nodes_and_edges_of_the_core(conn: Connection) -> None:
    """A note is free text; the node and the edge keep their author, the core."""
    ctx = _context(conn)
    action = _node(conn, COMPILE)
    (edge,) = rows(conn, f"SELECT id FROM edges WHERE source_id = {action} AND type = 'writes'")
    ctx.set_node_note(action, "slow on Mondays")
    ctx.set_edge_note(int(str(edge[0])), "seen in the trace")
    assert _one(conn, f"SELECT note, plugin_id FROM nodes WHERE id = {action}") == (
        "slow on Mondays",
        None,
    )
    assert _one(conn, f"SELECT note, plugin_id FROM edges WHERE id = {edge[0]}") == (
        "seen in the trace",
        None,
    )
    ctx.set_node_note(action, None)
    assert _one(conn, f"SELECT note FROM nodes WHERE id = {action}") == (None,)


def test_ext_is_replaced_whole_and_only_for_its_own_plugin(conn: Connection) -> None:
    """Each plugin has one entry per element; a client reads it with ``json_extract``."""
    acme, other = _context(conn), _context(conn, "other")
    action = _node(conn, COMPILE)
    (edge,) = rows(conn, f"SELECT id FROM edges WHERE source_id = {action} AND type = 'writes'")
    acme.set_node_ext(action, {"us": 120, "headers": ["a.h"]})
    other.set_node_ext(action, {"cached": True})
    acme.set_node_ext(action, {"us": 90})
    acme.set_edge_ext(int(str(edge[0])), {"bytes": 4})
    assert acme.rows(
        "SELECT p.name, x.node_id, json_extract(x.data, '$.us'), json_extract(x.data,"
        " '$.headers'), json_extract(x.data, '$.cached') FROM ext x"
        " JOIN plugins p ON p.id = x.plugin_id WHERE x.node_id IS NOT NULL ORDER BY p.name"
    ) == [("acme", action, 90, None, None), ("other", action, None, None, 1)]
    assert acme.rows("SELECT edge_id, data FROM ext WHERE edge_id IS NOT NULL") == [
        (edge[0], '{"bytes": 4}')
    ]


def _edge(
    type_: str,
    source: str,
    target_: str,
    *,
    origin: str = "matched",
    facts: tuple[str, ...] = FACT,
    text: str = "why",
    kind: str | None = None,
) -> Callable[[Connection, EnrichContext], object]:
    """A call of ``add_edge`` between two nodes named by key, or by id for an unknown one."""

    def call(conn: Connection, ctx: EnrichContext) -> object:
        def end(key: str) -> int:
            return int(key) if key.isdecimal() else _node(conn, key)

        reason = Reason(text=text, facts=facts)
        return ctx.add_edge(
            type_, end(source), end(target_), origin=origin, reason=reason, kind=kind
        )

    return call


def _on_compile(
    write: Callable[[EnrichContext, int], object],
) -> Callable[[Connection, EnrichContext], object]:
    """A call on the node of the compile action."""
    return lambda conn, ctx: write(ctx, _node(conn, COMPILE))


REFUSALS: list[tuple[str, Callable[[Connection, EnrichContext], object], str]] = [
    # The schedule owns the waits; the schema refuses them too.
    (
        "waited_for",
        _edge("waited_for", "link:a::@1", COMPILE, origin="modeled"),
        "was refused: the schedule derives the waits after the plugins",
    ),
    (
        "reads without a kind",
        _edge("reads", "file:source:a.c", "link:a::@1"),
        "a reads edge has a kind, and no other edge has one",
    ),
    (
        "a kind on another edge",
        _edge("belongs_to", COMPILE, "target:b::@1", kind="explicit"),
        "a reads edge has a kind, and no other edge has one",
    ),
    (
        "no facts",
        _edge("belongs_to", COMPILE, "target:b::@1", facts=()),
        "its reason is a Reason with at least one fact",
    ),
    (
        "a command the report lacks",
        _edge("belongs_to", COMPILE, "target:b::@1", facts=("command:build:9",)),
        "fact 'command:build:9' leads to 0 rows of commands",
    ),
    (
        "a test name two tests share",
        _edge("belongs_to", COMPILE, "target:b::@1", facts=("test:t",)),
        "fact 'test:t' leads to 2 rows of tests",
    ),
    (
        "a test name two directories share",
        _edge("belongs_to", COMPILE, "target:b::@1", facts=("test:v",)),
        "fact 'test:v' leads to 2 rows of tests",
    ),
    (
        "a pointer of no kind",
        _edge("belongs_to", COMPILE, "target:b::@1", facts=("file:a.c",)),
        "fact 'file:a.c' is not <command|target|target_edge|test|session>:<value>",
    ),
    (
        "an end that is no node",
        _edge("belongs_to", COMPILE, "999"),
        "the report has no node 999",
    ),
    (
        "ends of the wrong types",
        _edge("writes", "file:source:a.c", COMPILE),
        "FOREIGN KEY constraint failed",
    ),
    (
        "an edge the core has",
        _edge("reads", "file:source:a.c", COMPILE, kind="discovered"),
        "UNIQUE constraint failed",
    ),
    (
        "an edge type of the plugin's own",
        _edge("depends", COMPILE, "target:b::@1"),
        "FOREIGN KEY constraint failed",
    ),
    (
        "an unknown origin",
        _edge("belongs_to", COMPILE, "target:b::@1", origin="guessed"),
        "FOREIGN KEY constraint failed",
    ),
    (
        "an empty reason",
        _edge("belongs_to", COMPILE, "target:b::@1", text=""),
        "CHECK constraint failed",
    ),
    # The edges row is written before edge_reads refuses the kind.
    (
        "an unknown read kind",
        _edge("reads", "file:build:liba.a", COMPILE, kind="guessed"),
        "FOREIGN KEY constraint failed",
    ),
    (
        "an action of no commands",
        lambda _, ctx: ctx.add_action("custom:x", "custom", []),
        "add_action('custom:x', 'custom', []) was refused: an action has at least one command",
    ),
    (
        "a key without its kind",
        lambda _, ctx: ctx.add_action("x", "custom", ["build:0"]),
        "its key starts with its kind 'custom'",
    ),
    (
        "a command the report lacks",
        lambda _, ctx: ctx.add_action("custom:x", "custom", ["build:9"]),
        "the report has no command 'build:9'",
    ),
    (
        "a command of another action",
        lambda _, ctx: ctx.add_action("custom:x", "custom", ["build:0", "build:1"]),
        f"build:1 already belongs to action {COMPILE}",
    ),
    (
        "commands of two sessions",
        lambda _, ctx: ctx.add_action("custom:x", "custom", ["build:0", "configure:1"]),
        "the commands of an action run in one session",
    ),
    # The nodes row is written before actions refuses the kind.
    (
        "an unknown action kind",
        lambda _, ctx: ctx.add_action("guess:x", "guess", ["build:0"]),
        "FOREIGN KEY constraint failed",
    ),
    (
        "a key the core has",
        lambda _, ctx: ctx.add_action("link:a::@1", "link", ["build:0"]),
        "UNIQUE constraint failed: nodes.key",
    ),
    (
        "a capacity of 0",
        lambda _, ctx: ctx.add_resource("pool", 0),
        "add_resource('pool', 0) was refused: CHECK constraint failed",
    ),
    (
        "a file that is no RootedPath",
        lambda _, ctx: ctx.file("/b/a.o"),  # pyright: ignore[reportArgumentType]
        "a file is a RootedPath",
    ),
    (
        "a relative external path",
        lambda _, ctx: ctx.file(RootedPath(root="external", path="a.h")),
        "CHECK constraint failed",
    ),
    (
        "an unknown target",
        lambda _, ctx: ctx.target("c::@1"),
        "target('c::@1') was refused: the report has no such target",
    ),
    (
        "attributes of a file",
        lambda conn, ctx: ctx.set_action(_node(conn, "file:build:a.o"), outcome="failed"),
        "the report has no action",
    ),
    (
        "an unknown outcome",
        _on_compile(lambda ctx, node: ctx.set_action(node, outcome="lost")),
        "FOREIGN KEY constraint failed",
    ),
    # The outcome is written before the phase is refused.
    (
        "a negative phase",
        _on_compile(
            lambda ctx, node: ctx.set_action(node, outcome="cache_hit", phases={"running": -1})
        ),
        "CHECK constraint failed",
    ),
    (
        "an unknown phase",
        _on_compile(lambda ctx, node: ctx.set_action(node, phases={"waiting": 1})),
        "FOREIGN KEY constraint failed",
    ),
    (
        "a note on no node",
        lambda _, ctx: ctx.set_node_note(999, "x"),
        "set_node_note(999) was refused: nodes has no row 999",
    ),
    (
        "a note on no edge",
        lambda _, ctx: ctx.set_edge_note(999, "x"),
        "set_edge_note(999) was refused: edges has no row 999",
    ),
    (
        "a note that is not text",
        _on_compile(lambda ctx, node: ctx.set_node_note(node, 5)),  # pyright: ignore[reportArgumentType]
        "a note is text or None",
    ),
    (
        "ext that is a list",
        _on_compile(lambda ctx, node: ctx.set_node_ext(node, [1])),  # pyright: ignore[reportArgumentType]
        "ext data is a dict with text keys",
    ),
    (
        "ext with a number as a key",
        _on_compile(lambda ctx, node: ctx.set_node_ext(node, {1: "x"})),  # pyright: ignore[reportArgumentType]
        "ext data is a dict with text keys",
    ),
    (
        "ext with NaN",
        _on_compile(lambda ctx, node: ctx.set_node_ext(node, {"x": math.nan})),
        "ext data is not JSON",
    ),
    (
        "ext with a set",
        _on_compile(lambda ctx, node: ctx.set_node_ext(node, {"x": {1}})),
        "ext data is not JSON",
    ),
    (
        "ext on no node",
        lambda _, ctx: ctx.set_node_ext(999, {"x": 1}),
        "set_node_ext(999) was refused: FOREIGN KEY constraint failed",
    ),
    (
        "ext on no edge",
        lambda _, ctx: ctx.set_edge_ext(999, {"x": 1}),
        "set_edge_ext(999) was refused: FOREIGN KEY constraint failed",
    ),
]


@pytest.mark.parametrize(
    ("call", "message"),
    [(call, message) for _, call, message in REFUSALS],
    ids=[name for name, _, _ in REFUSALS],
)
def test_a_refused_write_names_the_call_and_changes_nothing(
    conn: Connection, call: Callable[[Connection, EnrichContext], object], message: str
) -> None:
    """Rows a call wrote before the refusal are gone, and no transaction stays open."""
    ctx = _context(conn)
    ctx.set_node_ext(_node(conn, COMPILE), {"before": 1})
    before = list(conn.iterdump())
    with pytest.raises(PluginError) as raised:
        call(conn, ctx)
    assert normalize(str(raised.value)).startswith("plugin acme: ")
    assert message in normalize(str(raised.value))
    assert list(conn.iterdump()) == before
    assert not conn.in_transaction


def test_a_refused_write_inside_a_savepoint_keeps_what_came_before(conn: Connection) -> None:
    """Inside the pipeline's savepoint a refusal undoes only that call; earlier writes stay."""
    ctx = _context(conn)
    conn.execute("SAVEPOINT plugin")
    pool = ctx.add_resource("pool")
    with pytest.raises(PluginError):
        ctx.add_resource("pool")
    conn.execute("RELEASE plugin")
    assert rows(conn, "SELECT node_id FROM resources") == [(pool,)]
