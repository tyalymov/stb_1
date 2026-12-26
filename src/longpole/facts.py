"""The facts of a run, written into the tables of a new report.

:func:`write_facts` fills the fact tables of ``schema.sql`` from a
:class:`~longpole.run.Run`: the build header in ``meta`` and
``root_spellings``, then paths, hosts, sessions, commands, backtraces, target
facts, tests and warnings. It runs first on a report fresh from
:func:`longpole.database.create`, in one transaction, so it gives the rows
their ids itself and writes each table with one ``executemany``. A path or a
host is written once and referred to by every row that names it.

Snippet fields without a column of their own: ``stdout`` and ``stderr`` go to
columns of ``commands``; ``cmakeContent`` and ``traceFile`` name files in the
store and ``targetLabels`` repeats the labels of a target, all of which the run
holds already, so they are dropped; every other field goes to
``command_extra`` as JSON.

A snippet role or a target type that the lookup does not list, such as one of a
newer CMake, does not cost the report. The writer adds it to its lookup with
the description "not known to this longpole" and raises a ``store`` warning
that names it.

Example, a stored build whose compile ``build:1`` of target ``a`` wrote a
552-byte object, and whose compile ``build:5`` carried a field ``futureField``
that this longpole does not know:

    conn = database.create(Path("report.db.tmp"))
    write_facts(conn, records.load(store, store.find_build("latest"), repo_root=None))
    database.read(conn, "SELECT c.key, c.target_name, p.path, o.size_bytes"
                        " FROM command_outputs o JOIN commands c ON c.id = o.command_id"
                        " JOIN paths p ON p.id = o.path_id WHERE c.role = 'compile'")
    # rows=[("build:1", "a", "CMakeFiles/a.dir/gen_a.c.o", 552), ...]
    database.read(conn, "SELECT name, value_json FROM command_extra")
    # rows=[("futureField", "2")]
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Final

from longpole import database
from longpole.database import Connection, Value
from longpole.model import SystemInfo
from longpole.paths import RootedPath
from longpole.run import Backtrace, Command, Run

UNKNOWN: Final = "not known to this longpole"
"""The description of a lookup value the writer had to add."""

_COLUMN_FIELDS: Final = ("stdout", "stderr")
"""Snippet fields of ``extra`` that ``commands`` has a column for."""

_DROPPED_FIELDS: Final = frozenset({"cmakeContent", "targetLabels", "traceFile"})
"""Snippet fields of ``extra`` whose content the run holds elsewhere already."""

Row = tuple[Value, ...]


def write_facts(conn: Connection, run: Run) -> None:
    """Write the facts of the run into a report that :func:`database.create` just made.

    Everything is written in one transaction, so a failure leaves the report as
    it was. Every command must belong to a session of the run.

    Raises:
        KeyError: A command names a session, or a target edge a target, that the run lacks.
        IntegrityError: A fact breaks a constraint of the schema, such as two
            sessions of one kind.
    """
    tables = _Tables(run)
    with database.transaction(conn):
        new_values = [
            *_add_unknown(conn, "roles", "snippet role", (c.role for c in run.commands)),
            *_add_unknown(conn, "target_types", "target type", (t.type for t in run.targets.nodes)),
        ]
        tables.warnings.extend(("store", None, warning) for warning in new_values)
        tree = run.header.tree
        conn.execute(
            "UPDATE meta SET build = ?, key = ?, cmake_version = ?, generator = ?",
            (
                run.header.build,
                run.header.key,
                tree.cmake_version if tree is not None else None,
                tree.generator if tree is not None else None,
            ),
        )
        tables.insert(conn)


def _add_unknown(conn: Connection, lookup: str, what: str, values: Iterable[str]) -> list[str]:
    """Add the values the lookup lacks, and return a warning for each."""
    # The table name comes from write_facts, never from the run.
    known = {name for (name,) in conn.execute(f"SELECT name FROM {lookup}")}
    new = sorted(set(values) - known)
    conn.executemany(
        f"INSERT INTO {lookup} (name, description) VALUES (?, ?)",
        [(name, UNKNOWN) for name in new],
    )
    return [f"{what} {name} is {UNKNOWN}; the report keeps it as written" for name in new]


class _Tables:
    """The rows of every fact table, built in memory with the ids they will have.

    The report is new, so its ids start at 1 and each row can name another before
    either is written. Paths and hosts are interned as the rows ask for them.
    """

    def __init__(self, run: Run) -> None:
        """Build every row of the run."""
        self.paths: dict[RootedPath, int] = {}
        self.hosts: dict[SystemInfo, int] = {}
        self.sessions: list[Row] = []
        self.session_labels: list[Row] = []
        self.backtraces: list[Row] = []
        self.frames: list[Row] = []
        self.target_facts: list[Row] = []
        self.target_labels: list[Row] = []
        self.target_sources: list[Row] = []
        self.target_artifacts: list[Row] = []
        self.target_edges: list[Row] = []
        self.tests: list[Row] = []
        self.test_args: list[Row] = []
        self.test_properties: list[Row] = []
        self.commands: list[Row] = []
        self.command_args: list[Row] = []
        self.command_outputs: list[Row] = []
        self.command_metrics: list[Row] = []
        self.command_host_load: list[Row] = []
        self.command_extra: list[Row] = []
        self.warnings: list[Row] = []
        self.root_spellings = _root_spellings(run)
        session_ids = self._sessions(run)
        self._targets(run)
        self._tests(run)
        for command_id, command in enumerate(run.commands, start=1):
            self._command(command_id, session_ids[command.session], command)
        self.warnings.extend(("store", None, warning) for warning in run.warnings)

    def _sessions(self, run: Run) -> dict[str, int]:
        """Add the sessions, their labels and capture warnings; return their ids by kind."""
        ids: dict[str, int] = {}
        for session_id, session in enumerate(run.sessions, start=1):
            ids[session.kind] = session_id
            host_id = self._host(session.host) if session.host is not None else None
            self.sessions.append(
                (
                    session_id,
                    session.kind,
                    session.operation,
                    session.start_ms,
                    session.duration_ms,
                    host_id,
                )
            )
            self.session_labels.extend(_listed(session_id, session.labels))
            self.warnings.extend(("capture", session_id, text) for text in session.warnings)
        return ids

    def _targets(self, run: Run) -> None:
        """Add the target facts with their lists, and the edges between them."""
        ids: dict[str, int] = {}
        for fact_id, target in enumerate(run.targets.nodes, start=1):
            ids[target.id] = fact_id
            self.target_facts.append(
                (
                    fact_id,
                    target.id,
                    target.name,
                    target.type,
                    int(target.imported),
                    self._backtrace(target.defined_at),
                )
            )
            self.target_labels.extend(_listed(fact_id, target.labels))
            self.target_sources.extend(
                (fact_id, position, self._path(s.path), int(s.generated), s.language)
                for position, s in enumerate(target.sources)
            )
            self.target_artifacts.extend(
                _listed(fact_id, [self._path(path) for path in target.artifacts])
            )
        self.target_edges.extend(
            (
                edge.kind,
                ids[edge.target],
                ids[edge.dependency] if edge.dependency is not None else None,
                edge.fragment,
                self._backtrace(edge.backtrace),
            )
            for edge in run.targets.edges
        )

    def _tests(self, run: Run) -> None:
        """Add the tests of the listing with their commands and properties."""
        for test_id, test in enumerate(run.tests, start=1):
            self.tests.append(
                (
                    test_id,
                    test.name,
                    test.config or None,
                    self._optional_path(test.program),
                    self._optional_path(test.working_dir),
                    self._backtrace(test.defined_at),
                )
            )
            self.test_args.extend(_listed(test_id, test.argv or ()))
            self.test_properties.extend(
                (test_id, name, json.dumps(value)) for name, value in test.properties.items()
            )

    def _command(self, command_id: int, session_id: int, command: Command) -> None:
        """Add one command with its arguments, outputs, measurements and unknown fields."""
        columns = {
            name: value
            for name in _COLUMN_FIELDS
            if isinstance(value := command.extra.get(name), str)
        }
        self.commands.append(
            (
                command_id,
                command.id,
                session_id,
                command.role,
                command.command_line,
                self._path(command.working_dir),
                command.result,
                command.start_ms,
                command.duration_ms,
                command.target,
                self._optional_path(command.source),
                command.language,
                command.config,
                command.test_name,
                columns.get("stdout"),
                columns.get("stderr"),
            )
        )
        self.command_args.extend(_listed(command_id, command.argv or ()))
        self.command_outputs.extend(
            (command_id, position, self._path(output.path), output.size)
            for position, output in enumerate(command.outputs)
        )
        if command.metrics is not None:
            metrics = command.metrics
            self.command_metrics.append(
                (command_id, metrics.max_rss_kib, metrics.user_time_us, metrics.system_time_us)
            )
        if command.host_load is not None:
            load = command.host_load
            self.command_host_load.append(
                (
                    command_id,
                    load.memory_used_before_kib,
                    load.memory_used_after_kib,
                    load.load_average_before,
                    load.load_average_after,
                )
            )
        self.command_extra.extend(
            (command_id, name, json.dumps(value))
            for name, value in command.extra.items()
            if name not in columns and name not in _DROPPED_FIELDS
        )

    def _path(self, path: RootedPath) -> int:
        """The id of the path, interning it on first use."""
        return self.paths.setdefault(path, len(self.paths) + 1)

    def _optional_path(self, path: RootedPath | None) -> int | None:
        """The id of the path, or ``None`` for no path."""
        return self._path(path) if path is not None else None

    def _host(self, host: SystemInfo) -> int:
        """The id of the host, interning it on first use; equal descriptions share one row.

        A core count of 0 or less, which CMake gives on some hosts, is written as
        NULL, as if CMake gave none, so one odd value does not cost the report.
        """
        host = replace(
            host,
            logical_cpus=_count(host.logical_cpus),
            physical_cpus=_count(host.physical_cpus),
        )
        return self.hosts.setdefault(host, len(self.hosts) + 1)

    def _backtrace(self, backtrace: Backtrace) -> int | None:
        """Add the backtrace with its frames and return its id; ``None`` for no frames."""
        if not backtrace:
            return None
        backtrace_id = len(self.backtraces) + 1
        self.backtraces.append((backtrace_id,))
        self.frames.extend(
            (backtrace_id, position, self._path(frame.file), frame.line, frame.command)
            for position, frame in enumerate(backtrace)
        )
        return backtrace_id

    def insert(self, conn: Connection) -> None:
        """Write every row, each table after the tables it refers to."""
        statements: list[tuple[str, Sequence[Row]]] = [
            (
                "INSERT INTO root_spellings (root, position, spelling) VALUES (?, ?, ?)",
                self.root_spellings,
            ),
            (
                "INSERT INTO paths (id, root, path) VALUES (?, ?, ?)",
                [(i, p.root, p.path) for p, i in self.paths.items()],
            ),
            (
                "INSERT INTO hosts (id, os_name, os_version, hostname, processor_name,"
                " logical_cpus, physical_cpus, total_memory_mib) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        i,
                        h.os_name,
                        h.os_version,
                        h.hostname,
                        h.processor_name,
                        h.logical_cpus,
                        h.physical_cpus,
                        h.total_memory_mib,
                    )
                    for h, i in self.hosts.items()
                ],
            ),
            (
                "INSERT INTO sessions (id, kind, operation, start_ms, duration_ms, host_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                self.sessions,
            ),
            (
                "INSERT INTO session_labels (session_id, position, label) VALUES (?, ?, ?)",
                self.session_labels,
            ),
            ("INSERT INTO backtraces (id) VALUES (?)", self.backtraces),
            (
                "INSERT INTO frames (backtrace_id, position, path_id, line, command)"
                " VALUES (?, ?, ?, ?, ?)",
                self.frames,
            ),
            (
                "INSERT INTO target_facts (id, fileapi_id, name, type, imported,"
                " defined_at_backtrace_id) VALUES (?, ?, ?, ?, ?, ?)",
                self.target_facts,
            ),
            (
                "INSERT INTO target_labels (target_fact_id, position, label) VALUES (?, ?, ?)",
                self.target_labels,
            ),
            (
                "INSERT INTO target_sources (target_fact_id, position, path_id, generated,"
                " language) VALUES (?, ?, ?, ?, ?)",
                self.target_sources,
            ),
            (
                "INSERT INTO target_artifacts (target_fact_id, position, path_id) VALUES (?, ?, ?)",
                self.target_artifacts,
            ),
            (
                "INSERT INTO target_edges (kind, target_fact_id, dependency_fact_id, fragment,"
                " backtrace_id) VALUES (?, ?, ?, ?, ?)",
                self.target_edges,
            ),
            (
                "INSERT INTO tests (id, name, config, program_path_id, working_dir_path_id,"
                " defined_at_backtrace_id) VALUES (?, ?, ?, ?, ?, ?)",
                self.tests,
            ),
            (
                "INSERT INTO test_args (test_id, position, arg) VALUES (?, ?, ?)",
                self.test_args,
            ),
            (
                "INSERT INTO test_properties (test_id, name, value_json) VALUES (?, ?, ?)",
                self.test_properties,
            ),
            (
                "INSERT INTO commands (id, key, session_id, role, command_line,"
                " working_dir_path_id, result, start_ms, duration_ms, target_name,"
                " source_path_id, language, config, test_name, stdout, stderr)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                self.commands,
            ),
            (
                "INSERT INTO command_args (command_id, position, arg) VALUES (?, ?, ?)",
                self.command_args,
            ),
            (
                "INSERT INTO command_outputs (command_id, position, path_id, size_bytes)"
                " VALUES (?, ?, ?, ?)",
                self.command_outputs,
            ),
            (
                "INSERT INTO command_metrics (command_id, max_rss_kib, user_time_us,"
                " system_time_us) VALUES (?, ?, ?, ?)",
                self.command_metrics,
            ),
            (
                "INSERT INTO command_host_load (command_id, memory_used_before_kib,"
                " memory_used_after_kib, load_average_before, load_average_after)"
                " VALUES (?, ?, ?, ?, ?)",
                self.command_host_load,
            ),
            (
                "INSERT INTO command_extra (command_id, name, value_json) VALUES (?, ?, ?)",
                self.command_extra,
            ),
            (
                "INSERT INTO warnings (source, session_id, text) VALUES (?, ?, ?)",
                self.warnings,
            ),
        ]
        for sql, rows in statements:
            conn.executemany(sql, rows)


def _root_spellings(run: Run) -> list[Row]:
    """Each root's spellings; position 0 is the resolved one that paths are relative to.

    A root whose resolved path the header does not know gets no rows, since a
    client could not tell which spelling to join a path to.
    """
    rows: list[Row] = []
    trees = (
        ("source", run.header.source_root, run.roots.source),
        ("build", run.header.build_dir, run.roots.build),
    )
    for root, resolved, spellings in trees:
        if resolved is not None:
            ordered = dict.fromkeys((resolved, *spellings))
            rows.extend((root, position, spelling) for position, spelling in enumerate(ordered))
    return rows


def _listed(owner_id: int, items: Iterable[Value]) -> list[Row]:
    """The rows of a list table: the owner, the position and the item."""
    return [(owner_id, position, item) for position, item in enumerate(items)]


def _count(cores: int | None) -> int | None:
    """A core count as ``hosts`` holds it: ``None`` unless it is at least 1."""
    return cores if cores is not None and cores > 0 else None
