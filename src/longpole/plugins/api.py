"""What a plugin is, and what each stage gives it.

An enrich plugin gets an :class:`EnrichContext` over the report database. It
reads with ordinary SQL through :meth:`EnrichContext.rows`, which refuses any
statement that would write or end the transaction. It writes only through the
methods of the context: new action, resource and file nodes, edges, an
action's outcome, placement and phases, notes, and its own ``ext`` entry. The
context records the plugin as the author of each node and edge it makes, so
the plugin cannot change what the core recorded or write as another plugin.

Each write is atomic. When a call breaks a rule, of the schema or one the
context checks itself, it raises :class:`~longpole.errors.PluginError` that
names the call, and the report is as it was before the call.

Example, a plugin ``acme`` that learned from a compile trace that the compile
``build:1`` of ``a.c`` read ``version.h``:

    rows = ctx.rows("SELECT action_id FROM commands WHERE key = ?", "build:1")
    # [(7,)]
    header = ctx.file(RootedPath(root="build", path="version.h"))
    # 12, the node file:build:version.h, made by acme since no step had made it
    edge = ctx.add_edge(
        "reads", header, 7, origin="measured", kind="discovered",
        reason=Reason(text="build:1 included version.h", facts=("command:build:1",)),
    )
    ctx.set_edge_ext(edge, {"us": 120})
    ctx.rows("SELECT data FROM ext WHERE edge_id = ?", edge)
    # [('{"us": 120}',)]
    ctx.add_edge("waited_for", 7, 8, origin="modeled", reason=...)
    # PluginError: plugin acme: add_edge('waited_for', 7, 8) was refused: the schedule
    # derives the waits after the plugins
"""

from __future__ import annotations

import json
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, Protocol, cast, runtime_checkable

from longpole import database
from longpole.database import Connection, Value
from longpole.errors import PluginError
from longpole.graph import GraphContext
from longpole.paths import PathRoots, RootedPath
from longpole.report import Report, Section

if TYPE_CHECKING:
    # longpole.export imports this module, so importing it back at run time is a cycle.
    from longpole.export import ExportDraft

PLUGIN_API_VERSION = 1
"""The plugin API this longpole provides; a plugin must declare exactly this."""

ENTRY_POINT_GROUP = "longpole.plugins"
"""Entry point group an installed package registers its plugins in."""

Stage = Literal["enrich", "export"]
"""The stages plugins take part in, in the order they run."""

_FACTS: Final = {
    "command": ("commands", "key", "command_id"),
    "target": ("target_facts", "fileapi_id", "target_fact_id"),
    "target_edge": ("target_edges", "CAST(id AS TEXT)", "target_edge_id"),
    "test": ("tests", "name", "test_id"),
    "session": ("sessions", "kind", "session_id"),
}
"""For each kind of fact pointer: the table of the fact, what the pointer gives of its row,
and the column of ``edge_facts`` that points at the row."""


@dataclass(frozen=True, kw_only=True)
class Reason:
    """Why an edge exists, in words and as pointers to facts of the report.

    Attributes:
        text: One sentence for a person.
        facts: At least one pointer, each to one row of the facts:
            ``command:<commands.key>``, ``target:<target_facts.fileapi_id>``,
            ``target_edge:<target_edges.id>``, ``test:<tests.name>`` (a name
            only one test has) or ``session:<sessions.kind>``.
    """

    text: str
    facts: tuple[str, ...]


class EnrichContext:
    """What an enrich plugin gets: the report to read, and the writes open to it.

    The core has built its graph before the plugins run, and each plugin
    sees what the plugins before it wrote. The schedule runs after all of
    them, so a plugin sees no ``waited_for`` edge and may not add one. Node
    and edge arguments are ids of ``nodes`` and ``edges``.
    """

    # plugin_id has no setter, so a context never writes as another plugin.

    def __init__(
        self,
        plugin_id: str,
        conn: Connection,
        *,
        roots: PathRoots,
        traces: Mapping[str, Path],
    ) -> None:
        """Make the context of a plugin whose row in ``plugins`` the caller wrote.

        ``traces`` maps a command key to its compile trace in the store.
        """
        row = conn.execute("SELECT id FROM plugins WHERE name = ?", (plugin_id,)).fetchone()
        if row is None:
            raise ValueError(f"the report has no plugins row for {plugin_id}")
        self._plugin_id = plugin_id
        self._author: int = row[0]
        self._conn = conn
        self._roots = roots
        self._traces = traces

    @property
    def plugin_id(self) -> str:
        """The plugin this context was made for, the author of everything it writes."""
        return self._plugin_id

    @property
    def roots(self) -> PathRoots:
        """The spellings of the source and build roots, to make a :class:`RootedPath`.

        They do not resolve symlinks, so rooting a path never asks the file system.
        """
        return self._roots

    def rows(self, sql: str, *params: Value) -> list[tuple[Value, ...]]:
        """The rows of one statement that only reads, such as a ``SELECT``.

        Raises:
            QueryError: The statement would write, end the transaction or open a
                savepoint, or is not valid SQL; it changed nothing.
        """
        return database.read(self._conn, sql, params).rows

    def trace(self, command: str) -> Path | None:
        """The compile trace stored for the command with this key, or ``None``."""
        return self._traces.get(command)

    def add_action(self, key: str, kind: str, commands: Sequence[str]) -> int:
        """Add an action of the commands with these keys, and return its node id.

        A command belongs to one action at most, so a command that the core or
        a plugin already put in an action is refused. The commands are those
        the core leaves out, such as wrappers, or none. The key starts with the
        kind, as ``compile:<...>``, and the commands ran in one session.
        """
        call = f"add_action({key!r}, {kind!r}, {list(commands)!r})"
        with self._write(call):
            if not commands:
                raise self._refused(call, "an action has at least one command")
            if key != kind and not key.startswith(f"{kind}:"):
                raise self._refused(call, f"its key starts with its kind {kind!r}")
            sessions: set[Value] = set()
            for command in commands:
                found = self._conn.execute(
                    "SELECT c.session_id, n.key FROM commands c"
                    " LEFT JOIN nodes n ON n.id = c.action_id WHERE c.key = ?",
                    (command,),
                ).fetchone()
                if found is None:
                    raise self._refused(call, f"the report has no command {command!r}")
                if found[1] is not None:
                    raise self._refused(call, f"{command} already belongs to action {found[1]}")
                sessions.add(found[0])
            if len(sessions) > 1:
                raise self._refused(call, "the commands of an action run in one session")
            node = self._add_node("action", key)
            self._conn.execute(
                "INSERT INTO actions (node_id, kind, session_id) VALUES (?, ?, ?)",
                (node, kind, sessions.pop()),
            )
            self._conn.executemany(
                "UPDATE commands SET action_id = ? WHERE key = ?",
                [(node, command) for command in commands],
            )
        return node

    def add_resource(self, name: str, capacity: int | None = None) -> int:
        """Add the resource ``resource:<name>``, held by at most ``capacity`` actions at once."""
        with self._write(f"add_resource({name!r}, {capacity!r})"):
            node = self._add_node("resource", f"resource:{name}")
            self._conn.execute(
                "INSERT INTO resources (node_id, name, capacity) VALUES (?, ?, ?)",
                (node, name, capacity),
            )
        return node

    def file(self, path: RootedPath) -> int:
        """The node id of the file, made with its path if no step has made it yet.

        A new file is ``generated`` when a command wrote it or a target lists
        it as a generated source.
        """
        call = f"file({path!r})"
        with self._write(call):
            if not isinstance(cast("object", path), RootedPath):
                raise self._refused(call, "a file is a RootedPath")
            where = (path.root, path.path)
            found = self._conn.execute(
                "SELECT f.node_id FROM files f JOIN paths p ON p.id = f.path_id"
                " WHERE p.root = ? AND p.path = ?",
                where,
            ).fetchone()
            if found is not None:
                return cast(int, found[0])
            path_row = self._conn.execute(
                "SELECT id FROM paths WHERE root = ? AND path = ?", where
            ).fetchone()
            if path_row is None:
                path_row = self._conn.execute(
                    "INSERT INTO paths (root, path) VALUES (?, ?) RETURNING id", where
                ).fetchone()
            path_id = path_row[0]
            node = self._add_node("file", f"file:{path.root}:{path.path}")
            self._conn.execute(
                "INSERT INTO files (node_id, path_id, generated) SELECT ?, ?, CASE WHEN"
                " EXISTS (SELECT 1 FROM command_outputs WHERE path_id = ?) OR EXISTS"
                " (SELECT 1 FROM target_sources WHERE path_id = ? AND generated = 1)"
                " THEN 1 ELSE 0 END",
                (node, path_id, path_id, path_id),
            )
        return node

    def target(self, fileapi_id: str) -> int:
        """The node id of the target with this File API id; the core made every target's node."""
        found = self._conn.execute(
            "SELECT t.node_id FROM targets t JOIN target_facts tf ON tf.id = t.target_fact_id"
            " WHERE tf.fileapi_id = ?",
            (fileapi_id,),
        ).fetchone()
        if found is None:
            raise self._refused(f"target({fileapi_id!r})", "the report has no such target")
        return cast(int, found[0])

    def add_edge(
        self,
        type: str,
        source: int,
        target: int,
        *,
        origin: str,
        reason: Reason,
        kind: str | None = None,
    ) -> int:
        """Add an edge of a type the lookup ``edge_types`` lists, and return its id.

        A ``reads`` edge has a ``kind`` from ``read_kinds``, and no other edge
        has one. A ``waited_for`` edge is refused: the schedule derives the
        waits after every plugin has run.
        """
        call = f"add_edge({type!r}, {source!r}, {target!r})"
        with self._write(call):
            if type == "waited_for":
                raise self._refused(call, "the schedule derives the waits after the plugins")
            if (type == "reads") != (kind is not None):
                raise self._refused(call, "a reads edge has a kind, and no other edge has one")
            if not isinstance(cast("object", reason), Reason) or not reason.facts:
                raise self._refused(call, "its reason is a Reason with at least one fact")
            facts = [self._fact(call, fact) for fact in reason.facts]
            ends = dict(
                self._conn.execute(
                    "SELECT id, type FROM nodes WHERE id IN (?, ?)", (source, target)
                ).fetchall()
            )
            for end in (source, target):
                if end not in ends:
                    raise self._refused(call, f"the report has no node {end!r}")
            (edge,) = self._conn.execute(
                "INSERT INTO edges (type, source_id, source_type, target_id, target_type,"
                " origin, reason_text, plugin_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    type,
                    source,
                    ends[source],
                    target,
                    ends[target],
                    origin,
                    reason.text,
                    self._author,
                ),
            ).fetchone()
            if kind is not None:
                self._conn.execute(
                    "INSERT INTO edge_reads (edge_id, kind) VALUES (?, ?)", (edge, kind)
                )
            for position, (column, fact_type, row) in enumerate(facts):
                self._conn.execute(
                    f"INSERT INTO edge_facts (edge_id, position, fact_type, {column})"
                    " VALUES (?, ?, ?, ?)",
                    (edge, position, fact_type, row),
                )
        return cast(int, edge)

    def set_action(
        self,
        node: int,
        *,
        outcome: str | None = None,
        placement: str | None = None,
        phases: Mapping[str, int] | None = None,
    ) -> None:
        """Set what is given of an action's outcome, placement and phases; the rest stays.

        ``phases`` replaces every phase of the action, in milliseconds per phase name.
        """
        call = f"set_action({node!r})"
        with self._write(call):
            found = self._conn.execute(
                "SELECT 1 FROM actions WHERE node_id = ?", (node,)
            ).fetchone()
            if found is None:
                raise self._refused(call, f"the report has no action {node!r}")
            if outcome is not None:
                self._conn.execute(
                    "UPDATE actions SET outcome = ? WHERE node_id = ?", (outcome, node)
                )
            if placement is not None:
                self._conn.execute(
                    "UPDATE actions SET placement = ? WHERE node_id = ?", (placement, node)
                )
            if phases is not None:
                self._conn.execute("DELETE FROM action_phases WHERE action_id = ?", (node,))
                self._conn.executemany(
                    "INSERT INTO action_phases (action_id, phase, duration_ms) VALUES (?, ?, ?)",
                    [(node, phase, ms) for phase, ms in phases.items()],
                )

    def set_node_note(self, node: int, note: str | None) -> None:
        """Replace the note of a node, made by anyone; ``None`` clears it."""
        self._set_note("nodes", node, note, f"set_node_note({node!r})")

    def set_edge_note(self, edge: int, note: str | None) -> None:
        """Replace the note of an edge, made by anyone; ``None`` clears it."""
        self._set_note("edges", edge, note, f"set_edge_note({edge!r})")

    def set_node_ext(self, node: int, data: dict[str, object]) -> None:
        """Replace this plugin's ``ext`` entry on a node with ``data`` as a JSON object."""
        self._set_ext("node_id", node, data, f"set_node_ext({node!r})")

    def set_edge_ext(self, edge: int, data: dict[str, object]) -> None:
        """Replace this plugin's ``ext`` entry on an edge with ``data`` as a JSON object."""
        self._set_ext("edge_id", edge, data, f"set_edge_ext({edge!r})")

    @contextmanager
    def _write(self, call: str) -> Generator[None]:
        """Run the statements of one call so that they all happen or none does.

        A constraint of the schema that refuses a statement becomes a
        :class:`PluginError` that names the call.
        """
        try:
            with database.savepoint(self._conn):
                yield
        except database.IntegrityError as exc:
            raise self._refused(call, str(exc)) from None

    def _refused(self, call: str, why: str) -> PluginError:
        return PluginError(f"plugin {self._plugin_id}: {call} was refused: {why}")

    def _add_node(self, type: str, key: str) -> int:
        """Write the ``nodes`` row of a new node; the caller writes its one subtype row."""
        (node,) = self._conn.execute(
            "INSERT INTO nodes (type, key, plugin_id) VALUES (?, ?, ?) RETURNING id",
            (type, key, self._author),
        ).fetchone()
        return cast(int, node)

    def _fact(self, call: str, fact: str) -> tuple[str, str, Value]:
        """The ``edge_facts`` column, fact type and row id a fact pointer leads to.

        Raises:
            PluginError: The pointer leads to no row, or to several.
        """
        # A plugin's call is not type-checked.
        if not isinstance(cast("object", fact), str):
            raise self._refused(call, f"fact {fact!r} is not text")
        kind, _, value = fact.partition(":")
        if kind not in _FACTS:
            raise self._refused(call, f"fact {fact!r} is not <{'|'.join(_FACTS)}>:<value>")
        table, by, column = _FACTS[kind]
        found = self._conn.execute(f"SELECT id FROM {table} WHERE {by} = ?", (value,)).fetchall()
        if len(found) != 1:
            raise self._refused(call, f"fact {fact!r} leads to {len(found)} rows of {table}")
        return column, kind, found[0][0]

    def _set_note(self, table: str, element: int, note: str | None, call: str) -> None:
        with self._write(call):
            if note is not None and not isinstance(cast("object", note), str):
                raise self._refused(call, "a note is text or None")
            found = self._conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (element,))
            if found.fetchone() is None:
                raise self._refused(call, f"{table} has no row {element!r}")
            self._conn.execute(f"UPDATE {table} SET note = ? WHERE id = ?", (note, element))

    def _set_ext(self, column: str, element: int, data: dict[str, object], call: str) -> None:
        # A plugin's call is not type-checked, and JSON would turn a key 1 into "1".
        entry = cast("object", data)
        keys = cast("dict[object, object]", entry) if isinstance(entry, dict) else None
        if keys is None or not all(isinstance(key, str) for key in keys):
            raise self._refused(call, "ext data is a dict with text keys")
        try:
            text = json.dumps(data, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise self._refused(call, f"ext data is not JSON: {exc}") from None
        with self._write(call):
            self._conn.execute(
                f"DELETE FROM ext WHERE {column} = ? AND plugin_id = ?", (element, self._author)
            )
            self._conn.execute(
                f"INSERT INTO ext ({column}, plugin_id, data) VALUES (?, ?, ?)",
                (element, self._author, text),
            )


@dataclass(frozen=True, kw_only=True)
class ExportContext:
    """What an export plugin gets: the report, read-only, and a way to render it.

    A plugin is called once for each format it lists in ``formats``, or for
    every format when it lists none (see :class:`ExportHook`), so a plugin
    without ``formats`` returns without touching the context for a format it
    does not handle. A format made of
    sections (``terminal``, ``markdown``) is put together by longpole: a
    plugin gives the text of the sections it knows how to draw with
    :meth:`render`, and every other section gets a generic key and value tree.
    A format that is one document (``perfetto``) is written whole with
    :meth:`write`.

    Attributes:
        plugin_id: The plugin this context was made for.
        report: The report being exported.
        format: The format asked for.
        rows: How many rows a table or list may have, or ``None`` for all. The
            export shrinks it, and calls the plugins again, when a text format
            has to fit a size limit.
    """

    plugin_id: str
    report: Report
    format: str
    rows: int | None
    _out: ExportDraft

    def section(self, plugin_id: str) -> Section | None:
        """The section with this section id, such as ``core.summary``, or ``None``."""
        return self.report.sections.get(plugin_id)

    def render(self, section: str, text: str) -> None:
        """Draw one section of a text format; longpole places the text in display order.

        Raises:
            PluginError: The report has no such section, another plugin (or
                this one) already drew it, or the format is one document.
        """
        self._out.render(self.plugin_id, section, text)

    def write(self, text: str) -> None:
        """Write the whole document of a one-document format.

        Raises:
            PluginError: The format is made of sections, or a plugin already
                wrote the document.
        """
        self._out.write(self.plugin_id, text)


class Plugin(Protocol):
    """A part of longpole that takes part in one stage or both.

    ``id`` names the plugin. ``api_version`` is the plugin API the plugin was
    written for. A plugin takes part in a stage by having the stage's hook, a
    method named after the stage; the hooks are optional.
    """

    id: str
    version: str
    api_version: int


@runtime_checkable
class EnrichHook(Plugin, Protocol):
    """A plugin with the enrich hook: fill the execution graph before the core analyses it.

    ``enrich`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it wrote is kept.
    """

    def enrich(self, ctx: GraphContext) -> tuple[str, ...]:
        """Add what this plugin knows of the run in ``ctx`` to the graph."""
        ...


@runtime_checkable
class ExportHook(Plugin, Protocol):
    """A plugin with the export hook: draw report sections, or write a whole document.

    ``export`` writes through ``ctx`` and returns warnings; raising means the
    plugin failed and nothing it drew is kept.

    A plugin may also have ``formats: tuple[str, ...]``, the formats it draws.
    The export stage calls it, and counts its outcome toward the exit code, only
    for those formats. It is not part of this protocol, so that a plugin
    without it is still recognised: such a plugin is called for every format.
    """

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Draw this plugin's part of ``ctx.format``."""
        ...
