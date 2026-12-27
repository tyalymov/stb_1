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
    reads        file -> link        matched   an object of a compile of the same target
    defined_in   test -> file        measured  the file of the add_test call, frame 0 of its
                                               backtrace
    reads        file -> test        matched   the program of the test, an artifact of a target
    belongs_to   test -> target      matched   the target whose artifact the test runs

A command wrote the files it names as outputs, unless it exited non-zero.

Every ``reads`` edge has kind ``explicit``. A file gets a node when an action
wrote it, a compile read it, a non-imported target lists it as an artifact or
a test that ran was defined in it; ``generated`` is 1 when a command wrote it
or a target lists it as a generated source. Its size stays in
``command_outputs``, one per command that names it.

Warnings with source ``graph``: a custom command that names a target the run
lacks, a file that two actions write, and a test that ran but is not in the
test listing.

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

from dataclasses import dataclass
from typing import Final

from longpole.core.actions import TARGETS_BY_NAME, first_commands
from longpole.database import Connection


@dataclass(frozen=True, kw_only=True)
class FactType:
    """Where the facts of one type live, and how an edge and a plugin point at them."""

    # The column of ``edge_facts`` that holds the id of the fact.
    column: str
    table: str
    # What a plugin's pointer ``<type>:<value>`` gives of the row, as SQL.
    pointer: str


FACT_TYPES: Final = {
    "command": FactType(column="command_id", table="commands", pointer="key"),
    "target": FactType(column="target_fact_id", table="target_facts", pointer="fileapi_id"),
    "target_edge": FactType(
        column="target_edge_id", table="target_edges", pointer="CAST(id AS TEXT)"
    ),
    "test": FactType(column="test_id", table="tests", pointer="name"),
}
"""Every type of fact an edge can point at, by its name in ``fact_types``."""

GENERATED: Final = (
    "CASE WHEN EXISTS (SELECT 1 FROM command_outputs o JOIN commands c ON c.id = o.command_id"
    " WHERE o.path_id = p.id AND COALESCE(c.result, 0) = 0)"
    " OR EXISTS (SELECT 1 FROM target_sources s WHERE s.path_id = p.id AND s.generated = 1)"
    " THEN 1 ELSE 0 END"
)
"""``files.generated`` of the path ``p``: 1 when a command wrote it or a target lists it as a
generated source."""


def insert_edge_facts(facts: str) -> str:
    """An ``INSERT`` of the rows of ``facts`` into ``edge_facts``, by edge and position.

    ``facts`` is a ``SELECT`` with the columns edge_id, position, fact_type and
    fact_id, the id of the row the fact points at; the ``INSERT`` puts that id
    in the column :data:`FACT_TYPES` names for the type.
    """
    columns = ", ".join(fact.column for fact in FACT_TYPES.values())
    ids = ", ".join(f"CASE WHEN f.fact_type = '{t}' THEN f.fact_id END" for t in FACT_TYPES)
    return (
        f"INSERT INTO edge_facts (edge_id, position, fact_type, {columns})"
        f" SELECT f.edge_id, f.position, f.fact_type, {ids} FROM ({facts}) f"
        " ORDER BY f.edge_id, f.position"
    )


_SHARED_CTES: Final = f"""
WITH first_commands AS ({first_commands()}),
targets_by_name AS ({TARGETS_BY_NAME}),
compiles_and_links AS (
    SELECT a.node_id AS action_id, a.kind, f.id AS first_id, f.key AS first_key,
        f.target_name, t.target_fact_id
    FROM actions a JOIN first_commands f ON f.action_id = a.node_id
    JOIN targets_by_name t ON t.name = f.target_name
    WHERE a.kind IN ('compile', 'link')
),
customs_naming_a_target AS (
    SELECT f.action_id, f.id, f.key, f.target_name
    FROM ({first_commands("c.target_name IS NOT NULL")}) f
    JOIN actions a ON a.node_id = f.action_id WHERE a.kind = 'custom'
),
customs_naming_none AS (
    SELECT a.node_id AS action_id, n.key AS action_key, f.id AS first_id
    FROM actions a JOIN nodes n ON n.id = a.node_id
    JOIN first_commands f ON f.action_id = a.node_id
    WHERE a.kind = 'custom' AND a.node_id NOT IN (SELECT action_id FROM customs_naming_a_target)
),
writers AS (
    SELECT DISTINCT c.action_id, o.path_id, c.id AS command_id, c.start_ms
    FROM command_outputs o JOIN commands c ON c.id = o.command_id
    WHERE c.action_id IS NOT NULL AND COALESCE(c.result, 0) = 0
),
action_outputs AS (SELECT DISTINCT action_id, path_id FROM writers),
built_artifacts AS (
    SELECT ta.path_id, tf.id AS target_fact_id FROM target_artifacts ta
    JOIN target_facts tf ON tf.id = ta.target_fact_id WHERE tf.imported = 0
),
fact_positions (position) AS (VALUES (0), (1))
"""
"""Common table expressions every rule may use:

    first_commands               the first command of each action
    targets_by_name              the target of each name one non-imported target has
    compiles_and_links           the compiles and links whose first command names such a name
    customs_naming_a_target      the first command of each custom action that names a target
    customs_naming_none          the custom actions whose commands name no target
    writers                      each command of an action with each file it wrote
    action_outputs               each action with each file its commands wrote
    built_artifacts              the artifacts of the non-imported targets
    fact_positions               the positions of an edge with two facts
"""

_COMPILE_AND_LINK_TARGETS: Final = """
SELECT 'belongs_to' AS type, cl.action_id AS source_id, tg.node_id AS target_id,
    'measured' AS origin, cl.first_key || ' names target ' || cl.target_name AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, 0 AS position,
    'command' AS fact_type, cl.first_id AS fact_id
FROM compiles_and_links cl JOIN targets tg ON tg.target_fact_id = cl.target_fact_id
"""

_NAMED_CUSTOM_TARGETS: Final = """
SELECT 'belongs_to' AS type, cn.action_id AS source_id, tg.node_id AS target_id,
    'measured' AS origin, cn.key || ' names target ' || cn.target_name AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, 0 AS position,
    'command' AS fact_type, cn.id AS fact_id
FROM customs_naming_a_target cn JOIN targets_by_name t ON t.name = cn.target_name
JOIN targets tg ON tg.target_fact_id = t.target_fact_id
"""

# All commands of a custom action name the same outputs, so the first one's outputs are the
# action's, in their order.
_GENERATED_CUSTOM_TARGETS: Final = """
SELECT 'belongs_to' AS type, cu.action_id AS source_id, tg.node_id AS target_id,
    'matched' AS origin,
    cu.action_key || ' makes a generated source of target ' || tf.fileapi_id AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, fp.position,
    CASE fp.position WHEN 0 THEN 'command' ELSE 'target' END AS fact_type,
    CASE fp.position WHEN 0 THEN cu.first_id ELSE tf.id END AS fact_id
FROM customs_naming_none cu JOIN command_outputs o ON o.command_id = cu.first_id
JOIN target_sources s ON s.path_id = o.path_id AND s.generated = 1
JOIN target_facts tf ON tf.id = s.target_fact_id AND tf.imported = 0
JOIN targets tg ON tg.target_fact_id = tf.id
CROSS JOIN fact_positions fp
"""

# A target that lists an output as a generated source has its edge already; the rule file
# adds nothing to it. Of several outputs with a rule file, the first names the reason.
_RULE_CUSTOM_TARGETS: Final = """
, ruled AS (
    SELECT cu.action_id, cu.action_key, cu.first_id, tf.id AS target_fact_id,
        MIN(o.position) AS output_position
    FROM customs_naming_none cu JOIN command_outputs o ON o.command_id = cu.first_id
    JOIN paths p ON p.id = o.path_id
    JOIN paths rp ON rp.root = p.root AND rp.path = p.path || '.rule'
    JOIN target_sources s ON s.path_id = rp.id
    JOIN target_facts tf ON tf.id = s.target_fact_id AND tf.imported = 0
    WHERE NOT EXISTS (
        SELECT 1 FROM command_outputs o2 JOIN target_sources s2 ON s2.path_id = o2.path_id
        WHERE o2.command_id = cu.first_id AND s2.target_fact_id = tf.id AND s2.generated = 1
    )
    GROUP BY cu.action_id, cu.action_key, cu.first_id, tf.id
)
SELECT 'belongs_to' AS type, r.action_id AS source_id, tg.node_id AS target_id,
    'matched' AS origin,
    r.action_key || ' makes ' || p.path || ', and target ' || tf.fileapi_id || ' lists '
        || p.path || '.rule as a source' AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, fp.position,
    CASE fp.position WHEN 0 THEN 'command' ELSE 'target' END AS fact_type,
    CASE fp.position WHEN 0 THEN r.first_id ELSE tf.id END AS fact_id
FROM ruled r
JOIN command_outputs o ON o.command_id = r.first_id AND o.position = r.output_position
JOIN paths p ON p.id = o.path_id
JOIN target_facts tf ON tf.id = r.target_fact_id
JOIN targets tg ON tg.target_fact_id = tf.id
CROSS JOIN fact_positions fp
"""

_FILE_PATHS: Final = """
SELECT path_id FROM action_outputs
UNION
SELECT c.source_path_id FROM commands c JOIN actions a ON a.node_id = c.action_id
WHERE a.kind = 'compile'
UNION
SELECT path_id FROM built_artifacts
UNION
SELECT fr.path_id FROM actions a JOIN tests t ON t.id = a.test_id
JOIN frames fr ON fr.backtrace_id = t.defined_at_backtrace_id AND fr.position = 0
"""

# Unlike action_outputs, each command that wrote the file is a row, since each is a fact.
_WRITES: Final = """
SELECT 'writes' AS type, w.action_id AS source_id, fl.node_id AS target_id,
    'measured' AS origin, n.key || ' wrote ' || p.path AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id,
    ROW_NUMBER() OVER (PARTITION BY w.action_id, w.path_id ORDER BY w.start_ms, w.command_id) - 1
        AS position,
    'command' AS fact_type, w.command_id AS fact_id
FROM writers w JOIN nodes n ON n.id = w.action_id JOIN paths p ON p.id = w.path_id
JOIN files fl ON fl.path_id = w.path_id
"""

_COMPILE_SOURCES: Final = """
SELECT 'reads' AS type, fl.node_id AS source_id, a.node_id AS target_id,
    'measured' AS origin, f.key || ' compiled ' || p.path AS reason_text,
    'explicit' AS read_kind, NULL AS backtrace_id, 0 AS position,
    'command' AS fact_type, f.id AS fact_id
FROM actions a JOIN first_commands f ON f.action_id = a.node_id
JOIN paths p ON p.id = f.source_path_id JOIN files fl ON fl.path_id = p.id
WHERE a.kind = 'compile'
"""

_ARTIFACTS: Final = """
SELECT 'artifact_of' AS type, fl.node_id AS source_id, tg.node_id AS target_id,
    'measured' AS origin,
    'the File API lists ' || p.path || ' as an artifact of ' || tf.name AS reason_text,
    NULL AS read_kind, NULL AS backtrace_id, 0 AS position,
    'target' AS fact_type, tf.id AS fact_id
FROM built_artifacts ba JOIN target_facts tf ON tf.id = ba.target_fact_id
JOIN targets tg ON tg.target_fact_id = tf.id
JOIN paths p ON p.id = ba.path_id JOIN files fl ON fl.path_id = ba.path_id
"""

# An object two compiles of the target wrote is read once, with the first compile as fact.
_LINK_INPUTS: Final = """
, inputs AS (
    SELECT l.action_id AS link_id, o.path_id, MIN(k.action_id) AS compile_id
    FROM compiles_and_links l
    JOIN compiles_and_links k ON k.target_fact_id = l.target_fact_id AND k.kind = 'compile'
    JOIN action_outputs o ON o.action_id = k.action_id
    JOIN paths p ON p.id = o.path_id
    -- A compile also writes precompiled headers, which no linker reads.
    WHERE l.kind = 'link' AND (p.path GLOB '*.o' OR p.path GLOB '*.obj')
    GROUP BY l.action_id, o.path_id
)
SELECT 'reads' AS type, fl.node_id AS source_id, i.link_id AS target_id,
    'matched' AS origin,
    n.key || ' links the objects its target''s compiles wrote' AS reason_text,
    'explicit' AS read_kind, NULL AS backtrace_id, fp.position, 'command' AS fact_type,
    CASE fp.position WHEN 0 THEN k.first_id ELSE l.first_id END AS fact_id
FROM inputs i JOIN compiles_and_links k ON k.action_id = i.compile_id
JOIN compiles_and_links l ON l.action_id = i.link_id
JOIN nodes n ON n.id = i.link_id JOIN files fl ON fl.path_id = i.path_id
CROSS JOIN fact_positions fp
"""

_TEST_DEFINITIONS: Final = """
SELECT 'defined_in' AS type, a.node_id AS source_id, fl.node_id AS target_id,
    'measured' AS origin,
    'the test listing puts add_test at ' || p.path || COALESCE(':' || CAST(fr.line AS TEXT), '')
        AS reason_text,
    NULL AS read_kind, t.defined_at_backtrace_id AS backtrace_id, 0 AS position,
    'test' AS fact_type, t.id AS fact_id
FROM actions a JOIN tests t ON t.id = a.test_id
JOIN frames fr ON fr.backtrace_id = t.defined_at_backtrace_id AND fr.position = 0
JOIN paths p ON p.id = fr.path_id JOIN files fl ON fl.path_id = fr.path_id
"""

_TEST_PROGRAMS: Final = """
SELECT 'reads' AS type, fl.node_id AS source_id, a.node_id AS target_id,
    'matched' AS origin, 'test ' || t.name || ' runs ' || p.path AS reason_text,
    'explicit' AS read_kind, t.defined_at_backtrace_id AS backtrace_id, 0 AS position,
    'test' AS fact_type, t.id AS fact_id
FROM actions a JOIN tests t ON t.id = a.test_id
JOIN paths p ON p.id = t.program_path_id JOIN files fl ON fl.path_id = p.id
WHERE t.program_path_id IN (SELECT path_id FROM built_artifacts)
"""

_TEST_TARGETS: Final = """
SELECT 'belongs_to' AS type, a.node_id AS source_id, tg.node_id AS target_id,
    'matched' AS origin,
    'test ' || t.name || ' runs ' || p.path || ', an artifact of ' || tf.fileapi_id
        AS reason_text,
    NULL AS read_kind, t.defined_at_backtrace_id AS backtrace_id, fp.position,
    CASE fp.position WHEN 0 THEN 'test' ELSE 'target' END AS fact_type,
    CASE fp.position WHEN 0 THEN t.id ELSE tf.id END AS fact_id
FROM actions a JOIN tests t ON t.id = a.test_id
JOIN built_artifacts ba ON ba.path_id = t.program_path_id
JOIN target_facts tf ON tf.id = ba.target_fact_id JOIN targets tg ON tg.target_fact_id = tf.id
JOIN paths p ON p.id = t.program_path_id
CROSS JOIN fact_positions fp
"""

_CUSTOM_WARNINGS: Final = """
SELECT cn.action_id AS first_action_id,
    cn.key || ' names target ' || cn.target_name || ', which the run lacks' AS text
FROM customs_naming_a_target cn
WHERE NOT EXISTS (
    SELECT 1 FROM target_facts tf WHERE tf.imported = 0 AND tf.name = cn.target_name
)
"""
"""A warning for each custom command that names a target the run lacks. A name that several
targets share is warned about once, when the actions are written."""

_UNTIED_TESTS: Final = """
SELECT a.node_id AS first_action_id,
    'test ' || f.test_name || COALESCE(
        ' ran in configuration ' || f.config || ' but is listed for '
            || (SELECT MIN(config) FROM tests WHERE name = f.test_name)
            || '; no program or target',
        ' ran but is not in the test listing') AS text
FROM actions a JOIN first_commands f ON f.action_id = a.node_id
WHERE a.kind = 'test' AND NOT EXISTS (
    SELECT 1 FROM tests t
    WHERE t.name = f.test_name AND COALESCE(t.config = f.config COLLATE NOCASE, TRUE)
)
"""

_SHARED_OUTPUTS: Final = """
SELECT p.root || ':' || p.path, n.key FROM action_outputs w
JOIN nodes n ON n.id = w.action_id JOIN paths p ON p.id = w.path_id
WHERE w.path_id IN (SELECT path_id FROM action_outputs GROUP BY path_id HAVING COUNT(*) > 1)
ORDER BY p.root, p.path, n.id
"""


def add_edges(conn: Connection) -> None:
    """Runs inside the caller's transaction."""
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
    _add_warnings(conn, _UNTIED_TESTS)


def _add_edges(conn: Connection, rule: str) -> None:
    """Write the edges of a rule with their read kinds and facts.

    ``rule`` follows :data:`_SHARED_CTES`: a ``SELECT``, or more common table
    expressions and then one, whose rows have the columns type, source_id,
    target_id, origin, reason_text, read_kind, backtrace_id, position,
    fact_type and fact_id. Every row of one edge carries the same edge columns.
    """
    rows = f"({_SHARED_CTES}{rule}) r"
    same_edge = "e.type = r.type AND e.source_id = r.source_id AND e.target_id = r.target_id"
    # Without ORDER BY the ids would follow the query plan. They follow the action end of the
    # edge, so two reports of one build give the same ids; artifact_of has no action end and
    # goes by its target.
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
        insert_edge_facts(
            "SELECT DISTINCT e.id AS edge_id, r.position, r.fact_type, r.fact_id"
            f" FROM {rows} JOIN edges e ON {same_edge}"
        )
    )


def _add_files(conn: Connection) -> None:
    """Write a file node for each path of :data:`_FILE_PATHS`, keyed ``file:<root>:<path>``."""
    conn.execute(
        "INSERT INTO nodes (type, key) SELECT 'file', 'file:' || p.root || ':' || p.path"
        f" FROM paths p WHERE p.id IN ({_SHARED_CTES}{_FILE_PATHS}) ORDER BY p.id"
    )
    conn.execute(
        f"INSERT INTO files (node_id, path_id, generated) SELECT n.id, p.id, {GENERATED}"
        " FROM paths p JOIN nodes n ON n.key = 'file:' || p.root || ':' || p.path"
        " WHERE n.type = 'file'"
    )


def _add_warnings(conn: Connection, rule: str) -> None:
    """Write the warnings of a rule whose rows are a ``first_action_id`` and a ``text``."""
    conn.execute(
        "INSERT INTO warnings (source, text) SELECT 'graph', r.text"
        f" FROM ({_SHARED_CTES}{rule}) r ORDER BY r.first_action_id"
    )


def _add_shared_output_warnings(conn: Connection) -> None:
    """Warn of each file that several actions write, naming them in the order they started.

    Python joins the names, since SQLite before 3.44 cannot order ``group_concat``.
    """
    writers: dict[str, list[str]] = {}
    for path, action in conn.execute(f"{_SHARED_CTES}{_SHARED_OUTPUTS}"):
        writers.setdefault(path, []).append(action)
    conn.executemany(
        "INSERT INTO warnings (source, text) VALUES ('graph', ?)",
        [(f"{path} is written by {', '.join(found)}",) for path, found in writers.items()],
    )
