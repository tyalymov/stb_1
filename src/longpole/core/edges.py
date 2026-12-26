"""The second step of the core: the files of the build and the edges between the nodes.

:func:`add_edges` runs after :mod:`longpole.core.actions` and joins its action
and target nodes with the facts of the run. Each rule is one ``SELECT`` that
gives a row for each edge and fact, in the columns :func:`_add_edges` reads:

    edge         from -> to          origin    the rule
    belongs_to   compile, link ->    measured  its first command names a target that one
                 target                        non-imported target has
    belongs_to   custom -> target    measured  a command names the target, as a build event does
    belongs_to   custom -> target    matched   otherwise, the target lists an output as a
                                               generated source, or lists <output>.rule
    writes       action -> file      measured  a command of the action wrote the file; each
                                               such command is a fact
    reads        file -> compile     measured  the source of the compile
    artifact_of  file -> target      measured  the File API lists the artifact
    reads        file -> link        matched   an output of a compile of the same target
    defined_in   test -> file        measured  the file of the add_test call, frame 0 of its
                                               backtrace
    reads        file -> test        matched   the program of the test, an artifact of a target
    belongs_to   test -> target      matched   the target whose artifact the test runs

Every ``reads`` edge has kind ``explicit``. A file gets a node when an action
wrote it, a compile read it, a non-imported target lists it as an artifact or
a test that ran was defined in it; ``generated`` is 1 when a command wrote it
or a target lists it as a generated source. Its size stays in
``command_outputs``, one per writer.

Warnings with source ``graph``: a custom command that names a target the run
lacks or that several targets share, a file that two actions write, and a test
that ran but is not in the test listing.

Example, the compile ``build:1`` of ``a.c`` for target ``a`` (``a::@1``),
which wrote ``a.o``:

    core.build(conn)
    database.read(conn, "SELECT e.type, s.key, t.key, e.reason_text FROM edges e"
                        " JOIN nodes s ON s.id = e.source_id"
                        " JOIN nodes t ON t.id = e.target_id ORDER BY e.id")
    # rows=[("belongs_to", "compile:a::@1:source:a.c", "target:a::@1",
    #        "build:1 names target a"),
    #       ("writes", "compile:a::@1:source:a.c", "file:build:a.o",
    #        "compile:a::@1:source:a.c wrote a.o"),
    #       ("reads", "file:source:a.c", "compile:a::@1:source:a.c", "build:1 compiled a.c")]
"""

from __future__ import annotations

from typing import Final

from longpole.database import Connection

_WITH: Final = """
WITH first_commands AS (
    SELECT * FROM (
        SELECT c.*, ROW_NUMBER() OVER (PARTITION BY c.action_id ORDER BY c.start_ms, c.key) AS n
        FROM commands c WHERE c.action_id IS NOT NULL
    ) numbered WHERE n = 1
),
unique_names AS (
    SELECT name, MIN(id) AS target_fact_id FROM target_facts WHERE imported = 0
    GROUP BY name HAVING COUNT(*) = 1
),
tied AS (
    SELECT a.node_id AS action_id, a.kind, f.id AS first_id, f.key AS first_key,
        f.target_name, u.target_fact_id
    FROM actions a JOIN first_commands f ON f.action_id = a.node_id
    JOIN unique_names u ON u.name = f.target_name
    WHERE a.kind IN ('compile', 'link')
),
named AS (
    SELECT * FROM (
        SELECT c.action_id, c.id, c.key, c.target_name,
            ROW_NUMBER() OVER (PARTITION BY c.action_id ORDER BY c.start_ms, c.key) AS n
        FROM commands c JOIN actions a ON a.node_id = c.action_id
        WHERE a.kind = 'custom' AND c.target_name IS NOT NULL
    ) numbered WHERE n = 1
),
unnamed AS (
    SELECT a.node_id AS action_id, n.key AS action_key, f.id AS first_id
    FROM actions a JOIN nodes n ON n.id = a.node_id
    JOIN first_commands f ON f.action_id = a.node_id
    WHERE a.kind = 'custom' AND a.node_id NOT IN (SELECT action_id FROM named)
),
owners AS (
    SELECT ta.path_id, tf.id AS target_fact_id FROM target_artifacts ta
    JOIN target_facts tf ON tf.id = ta.target_fact_id WHERE tf.imported = 0
),
two (position) AS (VALUES (0), (1))
"""
"""Views every rule may use. ``first_commands`` is the first command of each action;
``tied`` the compiles and links whose target name one target has; ``named`` the first
command of each custom action that names a target, and ``unnamed`` the custom actions
with none; ``owners`` the artifacts of non-imported targets; ``two`` the positions of an
edge with two facts."""

_COMPILE_AND_LINK_TARGETS: Final = """
SELECT 'belongs_to' AS type, t.action_id AS source_id, tg.node_id AS target_id,
    'measured' AS origin, t.first_key || ' names target ' || t.target_name AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, 0 AS position, 'command' AS fact_type,
    t.first_id AS command_id, NULL AS target_fact_id, NULL AS test_id
FROM tied t JOIN targets tg ON tg.target_fact_id = t.target_fact_id
"""

_NAMED_CUSTOM_TARGETS: Final = """
SELECT 'belongs_to' AS type, nm.action_id AS source_id, tg.node_id AS target_id,
    'measured' AS origin, nm.key || ' names target ' || nm.target_name AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, 0 AS position, 'command' AS fact_type,
    nm.id AS command_id, NULL AS target_fact_id, NULL AS test_id
FROM named nm JOIN unique_names u ON u.name = nm.target_name
JOIN targets tg ON tg.target_fact_id = u.target_fact_id
"""

# All commands of a custom action wrote the same files, so the first one's outputs are the
# action's, in their order.
_GENERATED_CUSTOM_TARGETS: Final = """
SELECT 'belongs_to' AS type, un.action_id AS source_id, tg.node_id AS target_id,
    'matched' AS origin,
    un.action_key || ' makes a generated source of target ' || tf.fileapi_id AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, two.position,
    CASE two.position WHEN 0 THEN 'command' ELSE 'target' END AS fact_type,
    CASE two.position WHEN 0 THEN un.first_id END AS command_id,
    CASE two.position WHEN 1 THEN tf.id END AS target_fact_id, NULL AS test_id
FROM unnamed un JOIN command_outputs o ON o.command_id = un.first_id
JOIN target_sources s ON s.path_id = o.path_id AND s.generated = 1
JOIN target_facts tf ON tf.id = s.target_fact_id AND tf.imported = 0
JOIN targets tg ON tg.target_fact_id = tf.id
CROSS JOIN two
"""

# A target that lists an output as a generated source has its edge already; the rule file
# adds nothing to it. Of several outputs with a rule file, the first names the reason.
_RULE_CUSTOM_TARGETS: Final = """
, ruled AS (
    SELECT un.action_id, un.action_key, un.first_id, tf.id AS target_fact_id,
        MIN(o.position) AS output_position
    FROM unnamed un JOIN command_outputs o ON o.command_id = un.first_id
    JOIN paths p ON p.id = o.path_id
    JOIN paths rp ON rp.root = p.root AND rp.path = p.path || '.rule'
    JOIN target_sources s ON s.path_id = rp.id
    JOIN target_facts tf ON tf.id = s.target_fact_id AND tf.imported = 0
    WHERE NOT EXISTS (
        SELECT 1 FROM command_outputs o2 JOIN target_sources s2 ON s2.path_id = o2.path_id
        WHERE o2.command_id = un.first_id AND s2.target_fact_id = tf.id AND s2.generated = 1
    )
    GROUP BY un.action_id, un.action_key, un.first_id, tf.id
)
SELECT 'belongs_to' AS type, r.action_id AS source_id, tg.node_id AS target_id,
    'matched' AS origin,
    r.action_key || ' makes ' || p.path || ', and target ' || tf.fileapi_id || ' lists '
        || p.path || '.rule as a source' AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, two.position,
    CASE two.position WHEN 0 THEN 'command' ELSE 'target' END AS fact_type,
    CASE two.position WHEN 0 THEN r.first_id END AS command_id,
    CASE two.position WHEN 1 THEN tf.id END AS target_fact_id, NULL AS test_id
FROM ruled r
JOIN command_outputs o ON o.command_id = r.first_id AND o.position = r.output_position
JOIN paths p ON p.id = o.path_id
JOIN target_facts tf ON tf.id = r.target_fact_id
JOIN targets tg ON tg.target_fact_id = tf.id
CROSS JOIN two
"""

_FILE_PATHS: Final = """
SELECT o.path_id FROM command_outputs o JOIN commands c ON c.id = o.command_id
WHERE c.action_id IS NOT NULL
UNION
SELECT c.source_path_id FROM commands c JOIN actions a ON a.node_id = c.action_id
WHERE a.kind = 'compile'
UNION
SELECT path_id FROM owners
UNION
SELECT fr.path_id FROM actions a JOIN tests t ON t.id = a.test_id
JOIN frames fr ON fr.backtrace_id = t.defined_at_backtrace_id AND fr.position = 0
"""
"""The paths that get a file node."""

_WRITES: Final = """
, writers AS (
    SELECT DISTINCT c.action_id, o.path_id, c.id AS command_id, c.start_ms, c.key
    FROM command_outputs o JOIN commands c ON c.id = o.command_id
    WHERE c.action_id IS NOT NULL
)
SELECT 'writes' AS type, w.action_id AS source_id, fl.node_id AS target_id,
    'measured' AS origin, n.key || ' wrote ' || p.path AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id,
    ROW_NUMBER() OVER (PARTITION BY w.action_id, w.path_id ORDER BY w.start_ms, w.key) - 1
        AS position,
    'command' AS fact_type, w.command_id, NULL AS target_fact_id, NULL AS test_id
FROM writers w JOIN nodes n ON n.id = w.action_id JOIN paths p ON p.id = w.path_id
JOIN files fl ON fl.path_id = w.path_id
"""

_COMPILE_SOURCES: Final = """
SELECT 'reads' AS type, fl.node_id AS source_id, a.node_id AS target_id,
    'measured' AS origin, f.key || ' compiled ' || p.path AS reason_text,
    'explicit' AS read_kind, NULL AS backtrace_id, 0 AS position, 'command' AS fact_type,
    f.id AS command_id, NULL AS target_fact_id, NULL AS test_id
FROM actions a JOIN first_commands f ON f.action_id = a.node_id
JOIN paths p ON p.id = f.source_path_id JOIN files fl ON fl.path_id = p.id
WHERE a.kind = 'compile'
"""

_ARTIFACTS: Final = """
SELECT 'artifact_of' AS type, fl.node_id AS source_id, tg.node_id AS target_id,
    'measured' AS origin,
    'the File API lists ' || p.path || ' as an artifact of ' || tf.name AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, 0 AS position, 'target' AS fact_type,
    NULL AS command_id, tf.id AS target_fact_id, NULL AS test_id
FROM owners ow JOIN target_facts tf ON tf.id = ow.target_fact_id
JOIN targets tg ON tg.target_fact_id = tf.id
JOIN paths p ON p.id = ow.path_id JOIN files fl ON fl.path_id = ow.path_id
"""

# An object two compiles of the target wrote is read once, with the first compile as fact.
_LINK_INPUTS: Final = """
, objects AS (
    SELECT DISTINCT c.action_id, o.path_id
    FROM command_outputs o JOIN commands c ON c.id = o.command_id
),
inputs AS (
    SELECT l.action_id AS link_id, o.path_id, MIN(k.action_id) AS compile_id
    FROM tied l JOIN tied k ON k.target_fact_id = l.target_fact_id AND k.kind = 'compile'
    JOIN objects o ON o.action_id = k.action_id
    WHERE l.kind = 'link'
    GROUP BY l.action_id, o.path_id
)
SELECT 'reads' AS type, fl.node_id AS source_id, i.link_id AS target_id,
    'matched' AS origin,
    n.key || ' links the objects its target''s compiles wrote' AS reason_text,
    'explicit' AS read_kind, NULL AS backtrace_id, two.position, 'command' AS fact_type,
    CASE two.position WHEN 0 THEN k.first_id ELSE l.first_id END AS command_id,
    NULL AS target_fact_id, NULL AS test_id
FROM inputs i JOIN tied k ON k.action_id = i.compile_id JOIN tied l ON l.action_id = i.link_id
JOIN nodes n ON n.id = i.link_id JOIN files fl ON fl.path_id = i.path_id
CROSS JOIN two
"""

_TEST_DEFINITIONS: Final = """
SELECT 'defined_in' AS type, a.node_id AS source_id, fl.node_id AS target_id,
    'measured' AS origin,
    'the test listing puts add_test at ' || p.path || COALESCE(':' || CAST(fr.line AS TEXT), '')
        AS reason_text,
    NULL AS read_kind, t.defined_at_backtrace_id AS backtrace_id, 0 AS position,
    'test' AS fact_type, NULL AS command_id, NULL AS target_fact_id, t.id AS test_id
FROM actions a JOIN tests t ON t.id = a.test_id
JOIN frames fr ON fr.backtrace_id = t.defined_at_backtrace_id AND fr.position = 0
JOIN paths p ON p.id = fr.path_id JOIN files fl ON fl.path_id = fr.path_id
"""

_TEST_PROGRAMS: Final = """
SELECT 'reads' AS type, fl.node_id AS source_id, a.node_id AS target_id,
    'matched' AS origin, 'test ' || t.name || ' runs ' || p.path AS reason_text,
    'explicit' AS read_kind, t.defined_at_backtrace_id AS backtrace_id, 0 AS position,
    'test' AS fact_type, NULL AS command_id, NULL AS target_fact_id, t.id AS test_id
FROM actions a JOIN tests t ON t.id = a.test_id
JOIN paths p ON p.id = t.program_path_id JOIN files fl ON fl.path_id = p.id
WHERE t.program_path_id IN (SELECT path_id FROM owners)
"""

_TEST_TARGETS: Final = """
SELECT 'belongs_to' AS type, a.node_id AS source_id, tg.node_id AS target_id,
    'matched' AS origin,
    'test ' || t.name || ' runs ' || p.path || ', an artifact of ' || tf.fileapi_id
        AS reason_text,
    NULL AS read_kind, t.defined_at_backtrace_id AS backtrace_id, two.position,
    CASE two.position WHEN 0 THEN 'test' ELSE 'target' END AS fact_type,
    NULL AS command_id, CASE two.position WHEN 1 THEN tf.id END AS target_fact_id,
    CASE two.position WHEN 0 THEN t.id END AS test_id
FROM actions a JOIN tests t ON t.id = a.test_id
JOIN owners ow ON ow.path_id = t.program_path_id
JOIN target_facts tf ON tf.id = ow.target_fact_id JOIN targets tg ON tg.target_fact_id = tf.id
JOIN paths p ON p.id = t.program_path_id
CROSS JOIN two
"""

_CUSTOM_WARNINGS: Final = """
, found AS (
    SELECT nm.action_id, nm.key, nm.target_name,
        (SELECT COUNT(*) FROM target_facts tf WHERE tf.imported = 0 AND tf.name = nm.target_name)
            AS targets
    FROM named nm
)
SELECT MIN(action_id) AS n, text FROM (
    SELECT action_id, CASE WHEN targets = 0
        THEN key || ' names target ' || target_name || ', which the run lacks'
        ELSE 'target name ' || target_name || ' belongs to several targets' END AS text
    FROM found WHERE targets <> 1
) notes GROUP BY text
"""
"""Each warning once, in the order of the first action that gives it."""

_UNLISTED_TESTS: Final = """
SELECT a.node_id AS n, 'test ' || f.test_name || ' ran but is not in the test listing' AS text
FROM actions a JOIN first_commands f ON f.action_id = a.node_id
WHERE a.kind = 'test' AND a.test_id IS NULL
"""

_SHARED_OUTPUTS: Final = """
SELECT p.root || ':' || p.path, n.key FROM (
    SELECT DISTINCT c.action_id, o.path_id
    FROM command_outputs o JOIN commands c ON c.id = o.command_id
    WHERE c.action_id IS NOT NULL
) w JOIN nodes n ON n.id = w.action_id JOIN paths p ON p.id = w.path_id
WHERE w.path_id IN (
    SELECT o.path_id FROM command_outputs o JOIN commands c ON c.id = o.command_id
    GROUP BY o.path_id HAVING COUNT(DISTINCT c.action_id) > 1
)
ORDER BY p.root, p.path, n.id
"""


def add_edges(conn: Connection) -> None:
    """Write the file nodes and the edges of the core, after the actions and targets.

    It runs inside the caller's transaction.
    """
    _add_edges(conn, _COMPILE_AND_LINK_TARGETS)
    _add_edges(conn, _NAMED_CUSTOM_TARGETS)
    _add_edges(conn, _GENERATED_CUSTOM_TARGETS)
    _add_edges(conn, _RULE_CUSTOM_TARGETS)
    _add_warnings(conn, _CUSTOM_WARNINGS)
    _add_files(conn)
    _add_edges(conn, _WRITES)
    _add_shared_output_warnings(conn)
    _add_edges(conn, _COMPILE_SOURCES)
    _add_edges(conn, _ARTIFACTS)
    _add_edges(conn, _LINK_INPUTS)
    _add_edges(conn, _TEST_DEFINITIONS)
    _add_edges(conn, _TEST_PROGRAMS)
    _add_edges(conn, _TEST_TARGETS)
    _add_warnings(conn, _UNLISTED_TESTS)


def _add_edges(conn: Connection, rule: str) -> None:
    """Write the edges of a rule with their read kinds and facts.

    ``rule`` follows :data:`_WITH`: a ``SELECT``, or more views and then one, whose
    rows have the columns type, source_id, target_id, origin, reason_text,
    read_kind, backtrace_id, position, fact_type, command_id, target_fact_id and
    test_id. Every row of one edge carries the same edge columns.
    """
    rows = f"({_WITH}{rule}) r"
    same_edge = "e.type = r.type AND e.source_id = r.source_id AND e.target_id = r.target_id"
    # Without ORDER BY the ids would follow the query plan. They follow the actions, as the
    # old graph added its edges action by action; artifact_of has no action end and goes by
    # its target.
    conn.execute(
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text, reason_backtrace_id)"
        " SELECT * FROM (SELECT DISTINCT r.type, r.source_id, s.type AS source_type,"
        " r.target_id, t.type AS target_type, r.origin, r.reason_text, r.backtrace_id"
        f" FROM {rows} JOIN nodes s ON s.id = r.source_id JOIN nodes t ON t.id = r.target_id) d"
        " ORDER BY CASE WHEN d.source_type = 'action' THEN d.source_id ELSE d.target_id END,"
        " d.source_id, d.target_id"
    )
    conn.execute(
        "INSERT INTO edge_reads (edge_id, kind) SELECT DISTINCT e.id, r.read_kind"
        f" FROM {rows} JOIN edges e ON {same_edge} WHERE r.read_kind IS NOT NULL"
    )
    conn.execute(
        "INSERT INTO edge_facts (edge_id, position, fact_type, command_id, target_fact_id,"
        " test_id) SELECT * FROM (SELECT DISTINCT e.id, r.position, r.fact_type, r.command_id,"
        f" r.target_fact_id, r.test_id FROM {rows} JOIN edges e ON {same_edge}) d"
        " ORDER BY d.id, d.position"
    )


def _add_files(conn: Connection) -> None:
    """Write a file node for each path of :data:`_FILE_PATHS`, keyed ``file:<root>:<path>``."""
    conn.execute(
        "INSERT INTO nodes (type, key) SELECT 'file', 'file:' || p.root || ':' || p.path"
        f" FROM paths p WHERE p.id IN ({_WITH}{_FILE_PATHS}) ORDER BY p.id"
    )
    conn.execute(
        "INSERT INTO files (node_id, path_id, generated)"
        " SELECT n.id, p.id, CASE WHEN EXISTS (SELECT 1 FROM command_outputs o"
        " WHERE o.path_id = p.id) OR EXISTS (SELECT 1 FROM target_sources s"
        " WHERE s.path_id = p.id AND s.generated = 1) THEN 1 ELSE 0 END"
        " FROM paths p JOIN nodes n ON n.key = 'file:' || p.root || ':' || p.path"
        " WHERE n.type = 'file'"
    )


def _add_warnings(conn: Connection, rule: str) -> None:
    """Write the warnings of a rule whose rows are an order ``n`` and a ``text``."""
    conn.execute(
        f"INSERT INTO warnings (source, text) SELECT 'graph', r.text FROM ({_WITH}{rule}) r"
        " ORDER BY r.n"
    )


def _add_shared_output_warnings(conn: Connection) -> None:
    """Warn of each file that several actions write, naming them in the order they started.

    Python joins the names, since a portable ``group_concat`` cannot be ordered.
    """
    writers: dict[str, list[str]] = {}
    for path, action in conn.execute(_SHARED_OUTPUTS):
        writers.setdefault(path, []).append(action)
    conn.executemany(
        "INSERT INTO warnings (source, text) VALUES ('graph', ?)",
        [(f"{path} is written by {', '.join(found)}",) for path, found in writers.items()],
    )
