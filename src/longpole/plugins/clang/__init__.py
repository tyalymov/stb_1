"""The ``clang`` plugin, where Clang spends its compile time: ``docs/plugins/clang.md``."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from functools import cache
from pathlib import Path
from typing import cast

from longpole import __version__
from longpole.paths import Root, RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, EnrichContext, Reason
from longpole.plugins.clang.trace import Include, TraceSummary, summarize

# Every command with its working directory made absolute on the machine of the build, through
# the spelling of its root at position 0, the one with symlinks resolved; its compile action, if
# it has one; and its source. A working directory whose root has no spelling stays relative.
_COMMANDS = """
SELECT c.id, c.key,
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
LEFT JOIN paths source ON source.id = c.source_path_id
ORDER BY c.id
"""


@dataclass(frozen=True, kw_only=True)
class _Compile:
    node: int
    key: str
    source: RootedPath


@dataclass(frozen=True, kw_only=True)
class _Command:
    id: int
    key: str
    trace: Path
    working_dir: str
    action: _Compile | None


class Clang:
    version = __version__
    api_version = PLUGIN_API_VERSION

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:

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
            summary = _read_trace(command, action, rooted, warnings)
            if summary is None:
                continue
            _add_trace(ctx, action, command, summary)
            traced.add(action.node)
            any_headers = any_headers or bool(summary.includes)
            any_include_time = any_include_time or bool(summary.headers_us)
        if not traced:
            warnings.append(
                "no compile traces: pass -ftime-trace to Clang (for example in CMAKE_CXX_FLAGS) "
                "with CMake 4.4 or newer; the CMake module already asks for compileTrace"
            )
        elif any_include_time and not any_headers:
            # Clang counts its predefines (``<command line>``) as Source time, so even a file
            # without includes reports a microsecond or two: the hint also fires for a project
            # in which no file includes anything.
            warnings.append(
                "the traces report include time but hold no include events: "
                "lower -ftime-trace-granularity (the default is 500 us)"
            )
        return tuple(warnings)


def _traced_commands(ctx: EnrichContext) -> list[_Command]:
    """The commands that have a trace in the store, in the order of the report."""
    found: list[_Command] = []
    for command_id, key, working_dir, node, action_key, root, path in ctx.rows(_COMMANDS):
        trace = ctx.trace(str(key))
        if trace is None:
            continue
        action = None
        if node is not None:
            source = RootedPath(root=cast("Root", root), path=str(path))
            action = _Compile(node=int(node), key=str(action_key), source=source)
        found.append(
            _Command(
                id=cast("int", command_id),
                key=str(key),
                trace=trace,
                working_dir=str(working_dir),
                action=action,
            )
        )
    return found


def _read_trace(
    command: _Command,
    action: _Compile,
    rooted: Callable[[str, str], RootedPath],
    warnings: list[str],
) -> TraceSummary | None:
    """``None`` if the trace cannot be used. The includes leave out the compile's source."""

    # Before the times are summed: a header may include itself under another spelling.
    def normalize(path: str) -> RootedPath:
        try:
            return rooted(path, command.working_dir)
        except ValueError:  # a relative path, and the compile has no directory to join it to
            return RootedPath(root="external", path=os.path.normpath(path))

    try:
        document = json.loads(command.trace.read_text(encoding="utf-8"))
        summary = summarize(document, normalize)
    except (OSError, ValueError) as exc:  # a pruned file, bad JSON or another format
        warnings.append(f"trace of {command.key} skipped: {exc}")
        return None
    headers: list[Include] = []
    for include in summary.includes:
        path = include.path
        if path.root == "external" and not path.path.startswith("/"):
            warnings.append(f"{command.key}: header {path.path} skipped, no base directory")
        elif path != action.source:  # the core already has the compile reading its source
            headers.append(include)
    return replace(summary, includes=tuple(headers))


def _add_trace(
    ctx: EnrichContext, action: _Compile, command: _Command, summary: TraceSummary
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
            "headers": len(summary.includes),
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
    for include in summary.includes:
        header = ctx.file(include.path)
        if header in read:
            continue
        edge = ctx.add_edge(
            "reads",
            header,
            action.node,
            origin="measured",
            kind="discovered",
            reason=Reason(
                # The times stay in ext: a reason says why the edge holds, and a measured
                # number in it would make each run's text differ.
                text=f"{command.key} included {include.path.path} (-ftime-trace)",
                facts=(("command", command.id),),
            ),
        )
        ctx.set_edge_ext(
            edge, {"us": include.us, "self_us": include.self_us, "count": include.count}
        )


PLUGIN = Clang()
