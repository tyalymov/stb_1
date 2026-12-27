"""Hand-made ``-ftime-trace`` files, and reports of runs with them, for tests of ``clang``."""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from longpole import database
from longpole.database import Value
from longpole.paths import PathRoots
from longpole.pipeline import write_report
from longpole.plugins.api import Plugin
from longpole.plugins.clang import ID, PLUGIN
from longpole.run import Command, Run
from tests.support.database import edge_facts, with_sessions
from tests.support.runs import command, run_of

LIGHT = "/s/include/light.hpp"


def pair(path: str, start: int, end: int, *, tid: int = 1) -> list[dict[str, object]]:
    """A ``Source`` async pair, as Clang 21 writes an include."""
    common: dict[str, object] = {"pid": 1, "tid": tid, "cat": "Source", "id": 0, "name": "Source"}
    return [
        {**common, "ph": "b", "ts": start, "args": {"detail": path}},
        {**common, "ph": "e", "ts": end},
    ]


def total(name: str, us: int, count: int = 1) -> dict[str, object]:
    """A ``Total <name>`` event."""
    return {
        "pid": 1, "tid": 9, "ph": "X", "ts": 0, "dur": us, "name": f"Total {name}",
        "args": {"count": count},
    }  # fmt: skip


def trace(*events: object, compiler: int = 5000) -> str:
    """The text of a trace file with these events and a compiler total."""
    return json.dumps({"traceEvents": [*events, total("ExecuteCompiler", compiler)]})


@dataclass(frozen=True, kw_only=True)
class Read:
    """A ``discovered`` read in the report.

    Attributes:
        plugin: The plugin that added it.
        origin: How it is known.
        reason: Its reason text.
        facts: Its facts as ``command:<key>``.
        ext: The ``ext`` entry of ``clang`` on it, or ``None``.
    """

    plugin: str | None
    origin: str
    reason: str
    facts: tuple[str, ...]
    ext: dict[str, Any] | None


_DISCOVERED = """
SELECT e.id, source.key, target.key, p.name, e.origin, e.reason_text, x.data
FROM edges e
JOIN edge_reads r ON r.edge_id = e.id AND r.kind = 'discovered'
JOIN nodes source ON source.id = e.source_id
JOIN nodes target ON target.id = e.target_id
LEFT JOIN plugins p ON p.id = e.plugin_id
LEFT JOIN ext x ON x.edge_id = e.id AND x.plugin_id = (SELECT id FROM plugins WHERE name = ?)
"""


@dataclass(frozen=True, kw_only=True)
class Reported:
    """A report written with ``clang``."""

    path: Path

    @property
    def clang_status(self) -> Value:
        ((status,),) = self.rows("SELECT status FROM plugins WHERE name = ?", ID)
        return status

    @property
    def clang_warnings(self) -> tuple[str, ...]:
        found = self.rows(
            "SELECT w.text FROM warnings w JOIN plugins p ON p.id = w.plugin_id"
            " WHERE p.name = ? ORDER BY w.id",
            ID,
        )
        return tuple(str(text) for (text,) in found)

    def rows(self, sql: str, *params: Value) -> list[tuple[Value, ...]]:
        """Every row a query on the report gives."""
        with closing(database.open_read_only(self.path)) as conn:
            return database.read(conn, sql, params).rows

    def discovered(self) -> dict[tuple[str, str], Read]:
        """The ``discovered`` reads, by the keys of (header file node, compile)."""
        with closing(database.open_read_only(self.path)) as conn:
            facts = edge_facts(conn)
            found = database.read(conn, _DISCOVERED, (ID,)).rows
        return {
            (str(header), str(compile_)): Read(
                plugin=None if plugin is None else str(plugin),
                origin=str(origin),
                reason=str(reason),
                facts=facts[int(str(edge))],
                ext=None if data is None else json.loads(str(data)),
            )
            for edge, header, compile_, plugin, origin, reason, data in found
        }

    def ext(self, key: str) -> dict[str, Any]:
        """The ``ext`` entry of ``clang`` on the node with this key; the node must have one."""
        (found,) = self.rows(
            "SELECT x.data FROM ext x JOIN nodes n ON n.id = x.node_id"
            " JOIN plugins p ON p.id = x.plugin_id WHERE n.key = ? AND p.name = ?",
            key,
            ID,
        )
        return json.loads(str(found[0]))


def with_clang(directory: Path, run: Run, *others: Plugin) -> Reported:
    """Write ``directory/report.db`` of the run with ``clang`` and the other plugins."""
    path = directory / "report.db"
    write_report(with_sessions(run), [PLUGIN, *others], path)
    return Reported(path=path)


def traced(
    directory: Path,
    traces: Mapping[int, str | None],
    *,
    compiles: int = 2,
    roots: PathRoots | None = None,
) -> Reported:
    """Report a run of compiles ``build:1`` (``a.cpp``), ``build:2``, ... with these traces.

    ``traces[n]`` is the text of the trace of ``build:n``, written to ``trace<n>.json``
    in ``directory``; ``None`` points the command at that file without writing it, as
    after a prune. ``roots`` replaces the run's path roots.
    """
    commands: list[Command] = []
    for n in range(1, compiles + 1):
        file = None
        if n in traces:
            file = directory / f"trace{n}.json"
            text = traces[n]
            if text is not None:
                file.write_text(text, encoding="utf-8")
        source = f"{'abcdef'[n - 1]}.cpp"
        commands.append(command(f"build:{n}", "compile", target="app", source=source, trace=file))
    run = run_of(*commands)
    return with_clang(directory, replace(run, roots=roots or run.roots))


def two_traces() -> dict[int, str]:
    """Traces of ``a.cpp`` (light, heavy 3000 us, sdk) and ``b.cpp`` (heavy 2000 us)."""
    heavy, sdk = "/s/include/heavy.hpp", "/sdk/usr/include/vector"
    return {
        1: trace(*pair(LIGHT, 100, 200), *pair(heavy, 300, 3300), *pair(sdk, 10, 90)),
        2: trace(*pair(heavy, 0, 2000), compiler=2500),
    }
