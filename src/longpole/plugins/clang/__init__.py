"""The ``clang`` plugin: where Clang spends its compile time, from ``-ftime-trace``.

It is not built in: select it with ``--plugins clang``. CMake stores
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
plugin writes no section and draws nothing in export. Nothing writes the graph
or its ``ext`` out yet, so today the one effect of the plugin outside the graph
is the file-rule wait shown below.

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

    longpole analyze --store store --plugins clang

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
* A header is rooted as the compiler spelled it: analyze does not resolve
  paths, to keep the file system out of it. A header reached through a symlink,
  or spelled in a different case on macOS, is a node apart from the output of
  the command that wrote it, so the file rule does not find that writer.
  Spellings that differ only by ``..`` or by being relative are one node, with
  their times added up.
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
from collections.abc import Callable
from dataclasses import asdict
from functools import cache
from pathlib import Path, PurePosixPath

from longpole import __version__
from longpole.graph import GraphContext
from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION
from longpole.plugins.clang.trace import TraceSummary, summarize
from longpole.run import Command

ID = "clang"

NO_TRACES_HINT = (
    "no compile traces: pass -ftime-trace to Clang (for example in CMAKE_CXX_FLAGS) "
    "with CMake 4.4 or newer; the CMake module already asks for compileTrace"
)
NO_HEADERS_HINT = (
    "the traces report include time but hold no include events: "
    "lower -ftime-trace-granularity (the default is 500 us)"
)

_Times = tuple[int, int, int]
"""``us``, ``self_us`` and ``count`` of one header in one compile, as in the edge's ``ext``."""


class Clang:
    """Plugin that reads the ``-ftime-trace`` documents of compile commands.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        graph_context: The hook takes the in-memory graph of ``analyze``, so
            ``report`` refuses to run it.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    graph_context = True

    def enrich(self, ctx: GraphContext) -> tuple[str, ...]:
        """Add what the traces of the compiles measured to the graph."""
        compiles = [
            node
            for node in ctx.nodes("action")
            if isinstance(node, ActionNode) and node.kind == "compile"
        ]
        by_command = {command_id: node for node in compiles for command_id in node.commands}

        # Many compiles include the same headers, and rooting them was a third of the trace work.
        @cache
        def rooted(path: str, base: str) -> RootedPath:
            return ctx.run.roots.rooted(path, base=base)

        warnings: list[str] = []
        traced: set[str] = set()
        any_headers = any_include_time = False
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
                    summary, headers = found
                    _add_trace(ctx, action, command, summary, headers)
                    traced.add(action.id)
                    any_headers = any_headers or bool(headers)
                    any_include_time = any_include_time or bool(summary.headers_us)
        if not traced:
            warnings.append(NO_TRACES_HINT)
        elif any_include_time and not any_headers:
            # Clang counts its predefines (``<command line>``) as Source time, so even a file
            # without includes reports a microsecond or two: the hint also fires for a project
            # in which no file includes anything.
            warnings.append(NO_HEADERS_HINT)
        return tuple(warnings)


def _read_trace(
    ctx: GraphContext,
    trace: Path,
    command: Command,
    action: ActionNode,
    rooted: Callable[[str, str], RootedPath],
    warnings: list[str],
) -> tuple[TraceSummary, dict[RootedPath, _Times]] | None:
    """Read and sum up the trace of a compile command; ``None`` if it cannot be used.

    Returns:
        The summary, and the times of each header the compile read, its source
        left out, with every spelling of one header added up.
    """
    try:
        document = json.loads(trace.read_text(encoding="utf-8"))
        summary = summarize(document)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        # a pruned file, bad JSON, another format, a number or nesting no one can read
        warnings.append(f"trace of {command.id} skipped: {exc}")
        return None
    base = ctx.run.header.absolute(command.working_dir)
    headers: dict[RootedPath, _Times] = {}
    for include in summary.includes:
        try:
            place = rooted(include.path, base)
        except ValueError:  # a relative path, and the compile has no directory to join it to
            warnings.append(f"{command.id}: header {include.path} skipped, no base directory")
            continue
        if place == action.source:  # the core already has the compile reading its source
            continue
        us, self_us, count = headers.get(place, (0, 0, 0))
        headers[place] = (us + include.us, self_us + include.self_us, count + include.count)
    return summary, headers


def _add_trace(
    ctx: GraphContext,
    action: ActionNode,
    command: Command,
    summary: TraceSummary,
    headers: dict[RootedPath, _Times],
) -> None:
    """Write the compile's ``ext`` and a ``discovered`` read of each header it read.

    A header that already has a ``reads`` edge to the compile keeps that edge,
    without clang's times.
    """
    ctx.set_ext(
        action.id,
        {
            "compiler_us": summary.compiler_us,
            "frontend_us": summary.frontend_us,
            "backend_us": summary.backend_us,
            "headers_us": summary.headers_us,
            "headers": len(headers),
            "phases": [asdict(phase) for phase in summary.phases],
        },
    )
    compiling = action.source.path if action.source else action.id
    for path, (us, self_us, count) in headers.items():
        header = ctx.file(path)
        # The graph takes one reads edge per pair; a plugin that ran earlier may have added it.
        if ctx.edges("reads", source=header, target=action.id):
            continue
        edge = ctx.add_edge(
            "reads",
            header,
            action.id,
            origin="measured",
            kind="discovered",
            reason=Reason(
                text=(
                    f"compiling {compiling} spent {us / 1000:.1f} ms "
                    f"in {PurePosixPath(path.path).name} (-ftime-trace)"
                ),
                facts=(f"command:{command.id}",),
            ),
        )
        ctx.set_ext(edge, {"us": us, "self_us": self_us, "count": count})


PLUGIN = Clang()
