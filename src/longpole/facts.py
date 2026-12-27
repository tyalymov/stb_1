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
    write_facts(conn, records.load(store, store.find_build("latest")))
    database.read(conn, "SELECT c.key, c.target_name, p.path, o.size_bytes"
                        " FROM command_outputs o JOIN commands c ON c.id = o.command_id"
                        " JOIN paths p ON p.id = o.path_id WHERE c.role = 'compile'")
    # rows=[("build:1", "a", "CMakeFiles/a.dir/gen_a.c.o", 552), ...]
    database.read(conn, "SELECT name, value_json FROM command_extra")
    # rows=[("futureField", "2")]
"""

from __future__ import annotations

import json
from collections.abc import Iterable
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

_TABLES: Final = (
    "root_spellings",
    "paths",
    "hosts",
    "sessions",
    "session_labels",
    "backtraces",
    "frames",
    "target_facts",
    "target_labels",
    "target_sources",
    "target_artifacts",
    "target_edges",
    "tests",
    "test_args",
    "test_properties",
    "commands",
    "command_args",
    "command_outputs",
    "command_metrics",
    "command_host_load",
    "command_extra",
    "warnings",
)
"""The fact tables, each after the tables it refers to."""

Row = dict[str, Value]
"""A row by column name."""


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
        for warning in new_values:
            tables.add("warnings", source="store", session_id=None, text=warning)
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
    either is written. Paths and hosts are interned as the rows ask for them. A
    row is a dict by column name, so each column is named where its value is made.
    """

    def __init__(self, run: Run) -> None:
        """Build every row of the run."""
        self.paths: dict[RootedPath, int] = {}
        self.hosts: dict[SystemInfo, int] = {}
        self.rows: dict[str, list[Row]] = {table: [] for table in _TABLES}
        self._root_spellings(run)
        session_ids = self._sessions(run)
        self._targets(run)
        self._tests(run)
        for command_id, command in enumerate(run.commands, start=1):
            self._command(command_id, session_ids[command.session], command)
        for warning in run.warnings:
            self.add("warnings", source="store", session_id=None, text=warning)
        self._interned()

    def add(self, table: str, **columns: Value) -> None:
        """Add a row to ``table``; every row of a table names the same columns."""
        self.rows[table].append(columns)

    def _root_spellings(self, run: Run) -> None:
        """Add each root's spellings; position 0 is the resolved one that paths are relative to.

        A root whose resolved path the header does not know gets no rows, since a
        client could not tell which spelling to join a path to.
        """
        tree = run.header.tree
        trees = (
            ("source", run.header.source_dir, run.roots.source),
            ("build", tree.build_dir if tree is not None else None, run.roots.build),
        )
        for root, resolved, spellings in trees:
            if resolved is not None:
                ordered = dict.fromkeys((resolved, *spellings))
                for position, spelling in enumerate(ordered):
                    self.add("root_spellings", root=root, position=position, spelling=spelling)

    def _sessions(self, run: Run) -> dict[str, int]:
        """Add the sessions, their labels and capture warnings; return their ids by kind."""
        ids: dict[str, int] = {}
        for session_id, session in enumerate(run.sessions, start=1):
            ids[session.kind] = session_id
            self.add(
                "sessions",
                id=session_id,
                kind=session.kind,
                operation=session.operation,
                start_ms=session.start_ms,
                duration_ms=session.duration_ms,
                host_id=self._host(session.host) if session.host is not None else None,
            )
            for position, label in enumerate(session.labels):
                self.add("session_labels", session_id=session_id, position=position, label=label)
            for text in session.warnings:
                self.add("warnings", source="capture", session_id=session_id, text=text)
        return ids

    def _targets(self, run: Run) -> None:
        """Add the target facts with their lists, and the edges between them."""
        ids: dict[str, int] = {}
        for fact_id, target in enumerate(run.targets.nodes, start=1):
            ids[target.id] = fact_id
            self.add(
                "target_facts",
                id=fact_id,
                fileapi_id=target.id,
                name=target.name,
                type=target.type,
                imported=int(target.imported),
                defined_at_backtrace_id=self._backtrace(target.defined_at),
            )
            for position, label in enumerate(target.labels):
                self.add("target_labels", target_fact_id=fact_id, position=position, label=label)
            for position, source in enumerate(target.sources):
                self.add(
                    "target_sources",
                    target_fact_id=fact_id,
                    position=position,
                    path_id=self._path(source.path),
                    generated=int(source.generated),
                    language=source.language,
                )
            for position, path in enumerate(target.artifacts):
                self.add(
                    "target_artifacts",
                    target_fact_id=fact_id,
                    position=position,
                    path_id=self._path(path),
                )
        for edge in run.targets.edges:
            self.add(
                "target_edges",
                kind=edge.kind,
                target_fact_id=ids[edge.target],
                dependency_fact_id=ids[edge.dependency] if edge.dependency is not None else None,
                fragment=edge.fragment,
                backtrace_id=self._backtrace(edge.backtrace),
            )

    def _tests(self, run: Run) -> None:
        """Add the tests of the listing with their commands and properties."""
        for test_id, test in enumerate(run.tests, start=1):
            self.add(
                "tests",
                id=test_id,
                name=test.name,
                config=test.config or None,
                program_path_id=self._optional_path(test.program),
                working_dir_path_id=self._optional_path(test.working_dir),
                defined_at_backtrace_id=self._backtrace(test.defined_at),
            )
            for position, arg in enumerate(test.argv or ()):
                self.add("test_args", test_id=test_id, position=position, arg=arg)
            for name, value in test.properties.items():
                self.add(
                    "test_properties", test_id=test_id, name=name, value_json=json.dumps(value)
                )

    def _command(self, command_id: int, session_id: int, command: Command) -> None:
        """Add one command with its arguments, outputs, measurements and unknown fields."""
        columns = {
            name: value
            for name in _COLUMN_FIELDS
            if isinstance(value := command.extra.get(name), str)
        }
        self.add(
            "commands",
            id=command_id,
            key=command.id,
            session_id=session_id,
            role=command.role,
            command_line=command.command_line,
            working_dir_path_id=self._path(command.working_dir),
            result=command.result,
            start_ms=command.start_ms,
            duration_ms=command.duration_ms,
            target_name=command.target,
            source_path_id=self._optional_path(command.source),
            language=command.language,
            config=command.config,
            test_name=command.test_name,
            stdout=columns.get("stdout"),
            stderr=columns.get("stderr"),
        )
        for position, arg in enumerate(command.argv or ()):
            self.add("command_args", command_id=command_id, position=position, arg=arg)
        for position, output in enumerate(command.outputs):
            self.add(
                "command_outputs",
                command_id=command_id,
                position=position,
                path_id=self._path(output.path),
                size_bytes=output.size,
            )
        if command.metrics is not None:
            metrics = command.metrics
            self.add(
                "command_metrics",
                command_id=command_id,
                max_rss_kib=metrics.max_rss_kib,
                user_time_us=metrics.user_time_us,
                system_time_us=metrics.system_time_us,
            )
        if command.host_load is not None:
            load = command.host_load
            self.add(
                "command_host_load",
                command_id=command_id,
                memory_used_before_kib=load.memory_used_before_kib,
                memory_used_after_kib=load.memory_used_after_kib,
                load_average_before=load.load_average_before,
                load_average_after=load.load_average_after,
            )
        for name, value in command.extra.items():
            if name not in columns and name not in _DROPPED_FIELDS:
                self.add(
                    "command_extra", command_id=command_id, name=name, value_json=json.dumps(value)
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
        backtrace_id = len(self.rows["backtraces"]) + 1
        self.add("backtraces", id=backtrace_id)
        for position, frame in enumerate(backtrace):
            self.add(
                "frames",
                backtrace_id=backtrace_id,
                position=position,
                path_id=self._path(frame.file),
                line=frame.line,
                command=frame.command,
            )
        return backtrace_id

    def _interned(self) -> None:
        """Add the rows of the paths and hosts the other rows asked for; call it last."""
        for path, path_id in self.paths.items():
            self.add("paths", id=path_id, root=path.root, path=path.path)
        for host, host_id in self.hosts.items():
            self.add(
                "hosts",
                id=host_id,
                os_name=host.os_name,
                os_version=host.os_version,
                hostname=host.hostname,
                processor_name=host.processor_name,
                logical_cpus=host.logical_cpus,
                physical_cpus=host.physical_cpus,
                total_memory_mib=host.total_memory_mib,
            )

    def insert(self, conn: Connection) -> None:
        """Write every row, each table after the tables it refers to."""
        for table, rows in self.rows.items():
            if rows:
                # The table names come from _TABLES, never from the run.
                columns = list(rows[0])
                conn.executemany(
                    f"INSERT INTO {table} ({', '.join(columns)})"
                    f" VALUES ({', '.join('?' for _ in columns)})",
                    [tuple(row[column] for column in columns) for row in rows],
                )


def _count(cores: int | None) -> int | None:
    """A core count as ``hosts`` holds it: ``None`` unless it is at least 1."""
    return cores if cores is not None and cores > 0 else None
