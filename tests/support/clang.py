"""Hand-made ``-ftime-trace`` files and the runs they are attached to, for tests of ``clang``."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from longpole.enrich import enrich_run
from longpole.enriched import Enriched
from longpole.plugins import core_actions
from longpole.plugins.clang import PLUGIN
from longpole.run import Attachment, Run
from tests.support.runs import CMakeStandIn, command, run_of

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


def attachment(n: int, command_id: str | None, kind: str = "cmake-compile-trace") -> Attachment:
    """An attachment of ``core.cmake`` whose file is ``trace<n>.json`` in the store."""
    return Attachment(
        id=f"core.cmake/{n}",
        kind=kind,
        plugin="core.cmake",
        path=f"trace{n}.json",
        command=command_id,
    )


def enrich(
    store: Path,
    traces: dict[int, str],
    attachments: list[Attachment],
    *,
    compiles: int = 2,
    header: dict[str, Any] | None = None,
) -> Enriched:
    """Enrich a run of compiles ``build:1`` (``a.cpp``), ``build:2``, ... with these traces.

    ``header`` replaces fields of the run header, such as the root spellings.
    """
    for n, text in traces.items():
        (store / f"trace{n}.json").write_text(text, encoding="utf-8")
    run: Run = run_of(
        *(
            command(f"build:{n}", "compile", target="app", source=f"{'abcdef'[n - 1]}.cpp")
            for n in range(1, compiles + 1)
        )
    )
    run = replace(run, attachments=tuple(attachments), run=replace(run.run, **(header or {})))
    return enrich_run(run, [CMakeStandIn(), core_actions.PLUGIN, PLUGIN], store_root=store)


def two_traces() -> dict[int, str]:
    """Traces of ``a.cpp`` (light, heavy 3000 us, sdk) and ``b.cpp`` (heavy 2000 us)."""
    return {
        1: trace(*pair(LIGHT, 100, 200), *pair(HEAVY, 300, 3300), *pair(SDK, 10, 90)),
        2: trace(*pair(HEAVY, 0, 2000), compiler=2500),
    }
