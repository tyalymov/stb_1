"""Hand-made ``-ftime-trace`` files and runs of compiles that have them, for tests of ``clang``."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from longpole.paths import PathRoots
from longpole.plugins.clang import PLUGIN
from longpole.run import Command, Run
from tests.support.runs import Analysed, EdgeEntry, analysed, command, run_of

HEAVY = "/s/include/heavy.hpp"
LIGHT = "/s/include/light.hpp"
SDK = "/sdk/usr/include/vector"


def pair(path: str, start: int, end: int) -> list[dict[str, object]]:
    """A ``Source`` async pair, as Clang 21 writes an include."""
    common: dict[str, object] = {"pid": 1, "tid": 1, "cat": "Source", "id": 0, "name": "Source"}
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


def discovered(result: Analysed) -> dict[tuple[str, str], EdgeEntry]:
    """The ``discovered`` reads of the graph, by (header file node, compile)."""
    return {
        (e.edge.source, e.edge.target): e
        for e in result.graph.edges
        if e.edge.type == "reads" and e.edge.kind == "discovered"
    }


def with_clang(run: Run, *, top: int = 10) -> Analysed:
    """Analyze the run with the core and ``clang``."""
    return analysed(run, PLUGIN, top=top)


def traced(
    directory: Path,
    traces: Mapping[int, str | None],
    *,
    compiles: int = 2,
    roots: PathRoots | None = None,
    top: int = 10,
) -> Analysed:
    """Analyze a run of compiles ``build:1`` (``a.cpp``), ``build:2``, ... with these traces.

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
    return with_clang(replace(run, roots=roots or run.roots), top=top)


def two_traces() -> dict[int, str]:
    """Traces of ``a.cpp`` (light, heavy 3000 us, sdk) and ``b.cpp`` (heavy 2000 us)."""
    return {
        1: trace(*pair(LIGHT, 100, 200), *pair(HEAVY, 300, 3300), *pair(SDK, 10, 90)),
        2: trace(*pair(HEAVY, 0, 2000), compiler=2500),
    }
