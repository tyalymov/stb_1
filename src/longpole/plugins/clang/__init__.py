"""The ``clang`` plugin: where Clang spends its compile time, from ``-ftime-trace``.

It is not built in: select it with ``--plugins "core.*,clang"``. CMake stores
the trace of a compile only when the project passes ``-ftime-trace`` to Clang
and CMake is 4.4 or newer; see ``docs/cmake-behaviors.md``.

It reads the compile actions of :mod:`longpole.core.graph` and the trace of each compile
command (``Command.trace``), and writes:

- ``ext["clang"]`` on each compile action: the compiler, frontend, backend and
  include totals, and every phase;
- a ``file`` node for each header, shared by all compiles and with the core:
  a header the build wrote is the node of that output;
- a ``reads`` edge of kind ``discovered`` from each header to each compile that
  read it, with the time of that header in that compile in ``ext["clang"]``.

A header is a plain dependency of the compile in the graph. The times are an
opaque blob in ``ext["clang"]``: longpole itself never reads them, and the
plugin writes no section and draws nothing in export.

Example: the project of :mod:`longpole.core.graph`, in which main.c
includes stdio.h and the generated version.h:

    src/CMakeLists.txt
        add_custom_command(OUTPUT version.h ...)
        add_library(util STATIC util.c)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
        target_include_directories(app PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
    src/main.c
        #include <stdio.h>
        #include "version.h"
        ...

configured in /tmp/lp-g0 with clang and with ``-ftime-trace
-ftime-trace-granularity=0`` in ``CMAKE_C_FLAGS``, so that the trace keeps
every event, built and measured as in that module, then analyzed with:

    longpole analyze --store store --plugins 'core.*,clang'

Before the plugin, the graph has the two compile actions, each reading only its
source, and the run has a trace for each compile command. ``@6890...`` is the
File API id of the ``src`` directory, shortened:

    file:source:main.c --reads explicit--> compile:app::@6890...:source:main.c  commands build:7
    file:source:util.c --reads explicit--> compile:util::@6890...:source:util.c commands build:1
    custom:build:version.h --writes--> file:build:version.h

    trace of build:7, main.c-80f6...json (426 events), among them:
        {"name": "Source", "ph": "b", "ts": 4598, "args": {"detail": "/tmp/lp-g0/build/version.h"}}
        {"name": "Source", "ph": "e", "ts": 4599}
        {"name": "Total ExecuteCompiler", "ph": "X", "dur": 5920}
        {"name": "Total Frontend", "ph": "X", "dur": 3719}
        {"name": "Total Backend", "ph": "X", "dur": 960}
        {"name": "Total Source", "ph": "X", "dur": 2}

After it, each compile action has ``ext["clang"]``, and main.c reads the 40
headers it included: 39 SDK headers, each a new file node rooted ``external``,
and version.h through the node the core made for the custom command's output:

    compile:app::@6890...:source:main.c
    |   ext {"compiler_us": 5920, "frontend_us": 3719, "backend_us": 960, "headers_us": 2,
    |        "headers": 40, "phases": [{"name": "ParseDeclarationOrFunctionDefinition",
    |        "us": 794, "count": 103}, ...]}
    |-- <--reads discovered--  file:build:version.h
    |       measured, reason "compiling main.c spent 0.0 ms in version.h (-ftime-trace)"
    |       fact command:build:7, ext {"us": 1, "self_us": 1, "count": 1}
    `-- <--reads discovered--  file:external:/Applications/Xcode.app/.../usr/include/stdio.h
            ...

    compile:util::@6890...:source:util.c
        ext {"compiler_us": 2406, "frontend_us": 379, "backend_us": 878, "headers_us": 1,
             "headers": 0, "phases": [...]}

The schedule then has compile main.c wait for the custom command by the file
rule, cause ``data``, "compile main.c reads version.h, written by custom command
version.h"; without the plugin it waits by the target rule, cause ``order``, "a
command of its own target".

With the default granularity of 500 us, as in ``-DCMAKE_C_FLAGS=-ftime-trace``
alone in /tmp/lp-demo2, the trace keeps only the headers that took 500 us or
more: main.c reads 15 SDK headers, stdio.h among them, but not version.h, so
it waits for the custom command by the target rule again. When no header is
left at all, the plugin warns "the traces report include time but hold no
include events: lower -ftime-trace-granularity (the default is 500 us)".

The rules behind it:

* There are no edges between headers: which header pulls in which differs from
  compile to compile because of include guards.
* A header outside the source and build trees is a file node rooted
  ``external``. A header that is the compile's own source gets no edge, as the
  core already has that read as ``explicit``.
* All times are integer microseconds, as in the trace; a header that costs
  under a millisecond is the common case.
* ``us`` of a header is inclusive: it holds the time of the headers it
  includes, so the ``us`` of different headers must not be added up;
  ``self_us`` adds up.
* A trace that cannot be used is a warning, not a failure: the plugin fails
  only on its own bugs. So is a trace whose command belongs to no compile
  action, and a second trace of one action. With no trace at all, or with
  include time but no include events, the plugin warns how to get them.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.plugins.clang.trace import Include, TraceSummary, summarize
from longpole.run import Command

ID = "clang"

NO_TRACES_HINT = (
    "no compile traces: pass -ftime-trace to Clang (for example in CMAKE_CXX_FLAGS) "
    "with CMake 4.4 or newer; `longpole enable` already asks for compileTrace"
)
NO_HEADERS_HINT = (
    "the traces report include time but hold no include events: "
    "lower -ftime-trace-granularity (the default is 500 us)"
)


@dataclass(frozen=True, kw_only=True)
class _Traced:
    """What the trace of one compile measured.

    Attributes:
        action: The compile.
        summary: The trace, summed up.
        headers: Each header the compile read, its source left out, with the
            times of every spelling of the header added up.
    """

    action: ActionNode
    summary: TraceSummary
    headers: dict[RootedPath, Include]


class Clang:
    """Plugin that reads the ``-ftime-trace`` documents of compile commands.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add what the traces of the compiles measured to the graph."""
        compiles = [
            node
            for node in ctx.nodes("action")
            if isinstance(node, ActionNode) and node.kind == "compile"
        ]
        by_command = {command_id: node for node in compiles for command_id in node.commands}
        # Many compiles include the same headers, and rooting them was a third of the trace work.
        rooted = lru_cache(maxsize=None)(ctx.run.roots.rooted)
        warnings: list[str] = []
        traced: dict[str, _Traced] = {}
        for command in ctx.run.commands:
            if command.trace is None:
                continue
            action = by_command.get(command.id)
            if action is None:
                warnings.append(f"trace of {command.id} belongs to no compile action, skipped")
            elif action.id in traced:
                warnings.append(
                    f"{action.id} has more than one trace; kept the first, "
                    f"skipped the one of {command.id}"
                )
            else:
                found = _read_trace(ctx, command.trace, command, action, rooted, warnings)
                if found is not None:
                    _add_trace(ctx, found, command)
                    traced[action.id] = found
        warnings.extend(_hints(list(traced.values())))
        return tuple(warnings)


def _read_trace(
    ctx: AnalyzeContext,
    trace: Path,
    command: Command,
    action: ActionNode,
    rooted: Callable[..., RootedPath],
    warnings: list[str],
) -> _Traced | None:
    """Read and sum up the trace of a compile command; ``None`` if it cannot be used."""
    try:
        document = json.loads(trace.read_text(encoding="utf-8"))
        summary = summarize(document)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        # a pruned file, bad JSON, another format, a number or nesting no one can read
        warnings.append(f"trace of {command.id} skipped: {exc}")
        return None
    base = ctx.run.header.absolute(command.working_dir)
    headers: dict[RootedPath, Include] = {}
    for include in summary.includes:
        try:
            place = rooted(include.path, base=base)
        except ValueError:  # a relative path, and the compile has no directory to join it to
            warnings.append(f"{command.id}: header {include.path} skipped, no base directory")
            continue
        if place == action.source:  # the core already has the compile reading its source
            continue
        seen = headers.get(place)
        headers[place] = (
            include
            if seen is None
            else Include(
                path=place.path,
                us=seen.us + include.us,
                self_us=seen.self_us + include.self_us,
                count=seen.count + include.count,
            )
        )
    return _Traced(action=action, summary=summary, headers=headers)


def _add_trace(ctx: AnalyzeContext, traced: _Traced, command: Command) -> None:
    """Write the compile's ``ext`` and a ``discovered`` read of each header it read."""
    action, summary = traced.action, traced.summary
    ctx.set_ext(
        action.id,
        {
            "compiler_us": summary.compiler_us,
            "frontend_us": summary.frontend_us,
            "backend_us": summary.backend_us,
            "headers_us": summary.headers_us,
            "headers": len(traced.headers),
            "phases": [asdict(phase) for phase in summary.phases],
        },
    )
    compiling = action.source.path if action.source else action.id
    for path, include in traced.headers.items():
        edge = ctx.add_edge(
            "reads",
            ctx.file(path),
            action.id,
            origin="measured",
            kind="discovered",
            reason=Reason(
                text=(
                    f"compiling {compiling} spent {include.us / 1000:.1f} ms "
                    f"in {PurePosixPath(path.path).name} (-ftime-trace)"
                ),
                facts=(f"command:{command.id}",),
            ),
        )
        ctx.set_ext(edge, {"us": include.us, "self_us": include.self_us, "count": include.count})


def _hints(traced: Sequence[_Traced]) -> list[str]:
    """What to change when the traces hold nothing or no headers."""
    if not traced:
        return [NO_TRACES_HINT]
    if not any(t.headers for t in traced) and any(t.summary.headers_us for t in traced):
        # Without Total Source time, the compiles may simply be C files with no includes.
        return [NO_HEADERS_HINT]
    return []


PLUGIN = Clang()
