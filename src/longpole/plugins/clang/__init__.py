"""The ``clang`` plugin: where Clang spends its compile time, from ``-ftime-trace``.

It is off by default: select it with ``longpole report --plugins clang``.
CMake stores the trace of a compile only when the project passes
``-ftime-trace`` to Clang and CMake is 4.4 or newer; see
``docs/cmake-behaviors.md``.

It reads the compile actions of the report and their commands, opens the
trace the store keeps for each command (:meth:`EnrichContext.trace`), and
writes:

- the ``ext`` entry ``clang`` of each compile action: the compiler, frontend,
  backend and include totals, the number of headers, and every phase;
- a ``file`` node for each header, shared by all compiles and with the core:
  a header the build wrote is the node of that output;
- a ``reads`` edge of kind ``discovered`` from each header to each compile that
  read it, with the time of that header in that compile in its ``ext`` entry.

A header is a plain dependency of the compile in the graph, so the schedule's
file rule takes it like any other read. The times are opaque JSON in ``ext``:
longpole itself never reads them.

Example: the test project ``tests/projects/codegen``, in which a custom
command writes hdr.h and main.c includes it:

    add_custom_command(OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/hdr.h ...)
    add_custom_target(headers DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/hdr.h)
    add_executable(uses_hdr main.c)
    add_dependencies(uses_hdr headers)

configured in /tmp/lp-g0/build with clang-19 and ``-ftime-trace
-ftime-trace-granularity=0`` in ``CMAKE_C_FLAGS``, so that the trace keeps
every event, built, then reported with:

    longpole report store --plugins clang

The core makes the compile ``build:3`` the action
``compile:uses_hdr::@6890427a1f51a3e7e1df:source:main.c`` (``compile:...main.c``
below), and its stored trace holds, among 121 events:

    {"name": "Source", "ph": "b", "ts": 1008, "args": {"detail": "/tmp/lp-g0/build/hdr.h"}}
    {"name": "Source", "ph": "e", "ts": 1010}
    {"name": "Total ExecuteCompiler", "ph": "X", "ts": 0, "dur": 2607, ...}
    {"name": "Total Frontend", "ph": "X", "ts": 0, "dur": 630, ...}
    {"name": "Total Backend", "ph": "X", "ts": 0, "dur": 1113, ...}
    {"name": "Total Source", "ph": "X", "ts": 0, "dur": 1, ...}

The plugin roots ``/tmp/lp-g0/build/hdr.h`` as ``build:hdr.h``, the node the
core made for the custom command's output, and writes:

    reads edge 10: file:build:hdr.h -> compile:...main.c
        kind discovered, origin measured, plugin clang, fact command:build:3
        reason "compiling main.c spent 0.0 ms in hdr.h (-ftime-trace)"
        ext {"us": 2, "self_us": 2, "count": 1}
    ext of compile:...main.c
        {"compiler_us": 2607, "frontend_us": 630, "backend_us": 1113, "headers_us": 1,
         "headers": 1, "phases": [{"name": "CodeGenPasses", "us": 633, "count": 1}, ...]}

The schedule then has the compile wait for the custom command by the file
rule, cause ``data``, "compile main.c reads hdr.h, written by custom command
hdr.h"; without the plugin it waits by the target rule, cause ``order``,
"uses_hdr is ordered after headers (CMakeLists.txt:20 add_dependencies)".

With the default granularity of 500 us, as with ``-DCMAKE_C_FLAGS=-ftime-trace``
alone, the trace keeps no include of hdr.h, the compile waits by the target
rule again, and the plugin warns "the traces report include time but hold no
include events: lower -ftime-trace-granularity (the default is 500 us)".

The rules behind it:

* There are no edges between headers: which header pulls in which differs from
  compile to compile because of include guards.
* A header outside the source and build trees is a file node rooted
  ``external``. A header that is the source of the compile's first command
  gets no edge, as the core already has that read as ``explicit``.
* A relative header path is joined to the command's working directory, made
  absolute with the first spelling of its root in ``root_spellings``.
* A header is rooted as the compiler spelled it: the plugin does not resolve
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
* A header that already has a ``reads`` edge to the compile, from the core or
  from a plugin that ran earlier, keeps that edge, without clang's times.
* A trace that cannot be used is a warning, not a failure: the plugin fails
  only on its own bugs. So is a trace whose command belongs to no compile
  action, and a second trace of one action. With no trace at all, or with
  include time but no include events, the plugin warns how to get them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import cast, get_args

from longpole import __version__
from longpole.paths import Root, RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, EnrichContext, Reason
from longpole.plugins.clang.trace import TraceSummary, summarize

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

# Every command with its working directory made absolute on the machine of the build, through
# the spelling of its root at position 0, the one with symlinks resolved; and, for a command of
# a compile action, that action and the source of its first command. A working directory whose
# root has no spelling stays relative.
_COMMANDS = """
WITH first AS (
    SELECT action_id, source_path_id,
        ROW_NUMBER() OVER (PARTITION BY action_id ORDER BY start_ms, key) AS place
    FROM commands WHERE action_id IS NOT NULL
)
SELECT c.key,
    CASE
        WHEN wd.root = 'external' OR spelling.spelling IS NULL THEN wd.path
        WHEN wd.path = '.' THEN spelling.spelling
        ELSE rtrim(spelling.spelling, '/') || '/' || wd.path
    END,
    a.node_id, n.key, source.root, source.path
FROM commands c
JOIN paths wd ON wd.id = c.working_dir_path_id
LEFT JOIN root_spellings spelling ON spelling.root = wd.root AND spelling.position = 0
LEFT JOIN actions a ON a.node_id = c.action_id AND a.kind = 'compile'
LEFT JOIN nodes n ON n.id = a.node_id
LEFT JOIN first f ON f.action_id = a.node_id AND f.place = 1
LEFT JOIN paths source ON source.id = f.source_path_id
ORDER BY c.id
"""


@dataclass(frozen=True, kw_only=True)
class _Compile:
    """A compile action: its node, its key and the source of its first command."""

    node: int
    key: str
    source: RootedPath | None


@dataclass(frozen=True, kw_only=True)
class _Command:
    """A command with a trace, and the compile action it belongs to, if any."""

    key: str
    trace: Path
    working_dir: str
    action: _Compile | None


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

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Add what the traces of the compiles measured to the report."""

        # Many compiles include the same headers, and rooting them was a third of the trace work.
        @cache
        def rooted(path: str, base: str) -> RootedPath:
            return ctx.roots.rooted(path, base=base)

        warnings: list[str] = []
        traced: set[int] = set()
        any_headers = any_include_time = False
        for command in _traced_commands(ctx):
            action = command.action
            if action is None:
                warnings.append(f"trace of {command.key} belongs to no compile action, skipped")
                continue
            if action.node in traced:
                warnings.append(
                    f"{action.key} has more than one trace; kept the first, "
                    f"skipped the one of {command.key}"
                )
                continue
            found = _read_trace(command, action, rooted, warnings)
            if found is None:
                continue
            summary, headers = found
            _add_trace(ctx, action, command.key, summary, headers)
            traced.add(action.node)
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


def _traced_commands(ctx: EnrichContext) -> list[_Command]:
    """The commands that have a trace in the store, in the order of the report."""
    found: list[_Command] = []
    for key, working_dir, node, action_key, root, path in ctx.rows(_COMMANDS):
        trace = ctx.trace(str(key))
        if trace is None:
            continue
        action = None
        if node is not None:
            source = None
            if root in get_args(Root) and path is not None:
                source = RootedPath(root=cast("Root", root), path=str(path))
            action = _Compile(node=int(node), key=str(action_key), source=source)
        found.append(
            _Command(key=str(key), trace=trace, working_dir=str(working_dir), action=action)
        )
    return found


def _read_trace(
    command: _Command,
    action: _Compile,
    rooted: Callable[[str, str], RootedPath],
    warnings: list[str],
) -> tuple[TraceSummary, dict[RootedPath, _Times]] | None:
    """Read and sum up the trace of a compile command; ``None`` if it cannot be used.

    Besides the summary, give the times of each header the compile read, its
    source left out, with every spelling of one header added up.
    """
    try:
        document = json.loads(command.trace.read_text(encoding="utf-8"))
        summary = summarize(document)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        # a pruned file, bad JSON, another format, a number or nesting no one can read
        warnings.append(f"trace of {command.key} skipped: {exc}")
        return None
    headers: dict[RootedPath, _Times] = {}
    for include in summary.includes:
        try:
            place = rooted(include.path, command.working_dir)
        except ValueError:  # a relative path, and the compile has no directory to join it to
            warnings.append(f"{command.key}: header {include.path} skipped, no base directory")
            continue
        if place == action.source:  # the core already has the compile reading its source
            continue
        us, self_us, count = headers.get(place, (0, 0, 0))
        headers[place] = (us + include.us, self_us + include.self_us, count + include.count)
    return summary, headers


def _add_trace(
    ctx: EnrichContext,
    action: _Compile,
    command: str,
    summary: TraceSummary,
    headers: dict[RootedPath, _Times],
) -> None:
    """Write the compile's ``ext`` and a ``discovered`` read of each header it read.

    A header that already has a ``reads`` edge to the compile keeps that edge,
    without clang's times.
    """
    ctx.set_node_ext(
        action.node,
        {
            "compiler_us": summary.compiler_us,
            "frontend_us": summary.frontend_us,
            "backend_us": summary.backend_us,
            "headers_us": summary.headers_us,
            "headers": len(headers),
            "phases": [asdict(phase) for phase in summary.phases],
        },
    )
    # The report takes one reads edge per pair; the core or an earlier plugin may have added it.
    read = {
        source
        for (source,) in ctx.rows(
            "SELECT source_id FROM edges WHERE type = 'reads' AND target_id = ?", action.node
        )
    }
    compiling = action.source.path if action.source else action.key
    for path, (us, self_us, count) in headers.items():
        header = ctx.file(path)
        if header in read:
            continue
        edge = ctx.add_edge(
            "reads",
            header,
            action.node,
            origin="measured",
            kind="discovered",
            reason=Reason(
                text=(
                    f"compiling {compiling} spent {us / 1000:.1f} ms "
                    f"in {PurePosixPath(path.path).name} (-ftime-trace)"
                ),
                facts=(f"command:{command}",),
            ),
        )
        ctx.set_edge_ext(edge, {"us": us, "self_us": self_us, "count": count})


PLUGIN = Clang()
