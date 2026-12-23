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
  read it, with the time of that header in that compile in ``ext["clang"]``;
- the ``clang`` section, and the terminal and Markdown tables of that section
  (see :mod:`longpole.plugins.clang.render`).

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
command of its own target". The section ranks what the traces measured, and the
export prints it.

With the default granularity of 500 us, as in ``-DCMAKE_C_FLAGS=-ftime-trace``
alone in /tmp/lp-demo2, the trace keeps only the headers that took 500 us or
more: main.c reads 15 SDK headers, stdio.h among them, but not version.h, so
it waits for the custom command by the target rule again. When no header is
left at all, the section has the hint "the traces report include time but hold
no include events: lower -ftime-trace-granularity (the default is 500 us)".

The rules behind it:

* There are no edges between headers: which header pulls in which differs from
  compile to compile because of include guards.
* A header outside the source and build trees is a file node rooted
  ``external``. A header that is the compile's own source gets no edge, as the
  core already has that read as ``explicit``.
* All times are integer microseconds, as in the trace; a header that costs
  under a millisecond is the common case.
* The section ranks headers by their inclusive time added up over all
  compiles, then the most expensive compiles, then the phases added up. The
  inclusive times of different headers overlap, because a header that includes
  another holds its time, so the column must not be summed; the self time is
  the one that adds up.
* A trace that cannot be used is a warning, not a failure: the plugin fails
  only on its own bugs. So is a trace whose command belongs to no compile
  action, and a second trace of one action.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason
from longpole.jsonfields import FieldError, load_dataclass
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext, ExportContext
from longpole.plugins.clang.trace import Include, Phase, TraceSummary, summarize
from longpole.run import Command

ID = "clang"

SECTION_VERSION = 1
"""Format version of the section data."""

NO_TRACES_HINT = (
    "no compile traces: pass -ftime-trace to Clang (for example in CMAKE_CXX_FLAGS) "
    "with CMake 4.4 or newer; `longpole enable` already asks for compileTrace"
)
NO_HEADERS_HINT = (
    "the traces report include time but hold no include events: "
    "lower -ftime-trace-granularity (the default is 500 us)"
)


@dataclass(frozen=True, kw_only=True)
class HeaderCost:
    """One header over all traced compiles.

    Attributes:
        path: The header.
        total_us: Inclusive time added up over compiles. It overlaps with the
            time of the headers that include this one or that it includes.
        self_us: ``total_us`` without the time of headers it includes directly;
            the one that can be added up.
        tus: In how many compiles the header was included.
        max_us: Inclusive time in the compile that spent most in it.
        worst: Action id of that compile.
    """

    path: RootedPath
    total_us: int
    self_us: int
    tus: int
    max_us: int
    worst: str


@dataclass(frozen=True, kw_only=True)
class CompileCost:
    """The totals of one traced compile; a time is ``None`` when the trace has none."""

    action: str
    source: RootedPath | None
    compiler_us: int | None
    frontend_us: int | None
    backend_us: int | None
    headers_us: int | None


@dataclass(frozen=True, kw_only=True)
class ClangSection:
    """The data of the ``clang`` section; all times are microseconds.

    Attributes:
        traced: Compile actions that have a trace.
        untraced: Compile actions that have none.
        headers: Headers by total inclusive time, at most ``--top``.
        compiles: Compiles by compiler time, longest first, at most ``--top``.
        phases: Phases added up over all compiles, longest first, at most ``--top``.
        hints: What to change when the section is empty or thin.
    """

    traced: int
    untraced: int
    headers: tuple[HeaderCost, ...]
    compiles: tuple[CompileCost, ...]
    phases: tuple[Phase, ...]
    hints: tuple[str, ...]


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
        formats: The formats the export hook draws.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    formats: tuple[str, ...] = ("terminal", "markdown")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add what the traces measured to the graph, then rank headers and compiles by it."""
        compiles = [
            node
            for node in ctx.nodes("action")
            if isinstance(node, ActionNode) and node.kind == "compile"
        ]
        warnings: list[str] = []
        traced = self._add_traces(ctx, compiles, warnings)
        self._write_section(ctx, traced, untraced=len(compiles) - len(traced))
        return tuple(warnings)

    def _add_traces(
        self, ctx: AnalyzeContext, compiles: Sequence[ActionNode], warnings: list[str]
    ) -> list[_Traced]:
        """Write the phases of each traced compile and the headers it read; return what was used."""
        by_command = {command_id: node for node in compiles for command_id in node.commands}
        # Many compiles include the same headers, and rooting them was a third of the trace work.
        rooted = lru_cache(maxsize=None)(ctx.run.roots.rooted)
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
        return list(traced.values())

    def _write_section(
        self, ctx: AnalyzeContext, traced: Sequence[_Traced], *, untraced: int
    ) -> None:
        """Rank the headers and compiles by the time the traces measured."""
        # Per header: (total, self, compiles, max, action of max).
        sums: dict[RootedPath, tuple[int, int, int, int, str]] = {}
        for compile_ in traced:
            for path, include in compile_.headers.items():
                us, self_us, action = include.us, include.self_us, compile_.action.id
                total, own, tus, top, worst = sums.get(path, (0, 0, 0, -1, ""))
                if us > top or (us == top and action < worst):
                    top, worst = us, action
                sums[path] = (total + us, own + self_us, tus + 1, top, worst)
        headers = [
            HeaderCost(path=path, total_us=total, self_us=own, tus=tus, max_us=top, worst=worst)
            for path, (total, own, tus, top, worst) in sums.items()
        ]
        headers.sort(key=lambda h: (-h.total_us, h.path.root, h.path.path))
        compiles = [
            CompileCost(
                action=c.action.id,
                source=c.action.source,
                compiler_us=c.summary.compiler_us,
                frontend_us=c.summary.frontend_us,
                backend_us=c.summary.backend_us,
                headers_us=c.summary.headers_us,
            )
            for c in traced
        ]
        compiles.sort(key=lambda c: (-(c.compiler_us or 0), c.action))
        hints: list[str] = []
        if not traced:
            hints.append(NO_TRACES_HINT)
        elif not headers and any(c.summary.headers_us for c in traced):
            # Without Total Source time, the compiles may simply be C files with no includes.
            hints.append(NO_HEADERS_HINT)
        ctx.set_section(
            ClangSection(
                traced=len(traced),
                untraced=untraced,
                headers=tuple(headers[: ctx.top]),
                compiles=tuple(compiles[: ctx.top]),
                phases=_sum_phases(c.summary for c in traced)[: ctx.top],
                hints=tuple(hints),
            ),
            version=SECTION_VERSION,
        )

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Draw the section as a table for the terminal and Markdown.

        A section of another version, or whose data does not fit, is left to
        the generic tree, and the plugin says so in a warning.
        """
        section = ctx.section(ID)
        if section is None:
            return ()
        if section.version != SECTION_VERSION:
            return (f"{ID}: section version {section.version} is not known, shown as a tree",)
        try:
            data = load_dataclass(ClangSection, section.data)
        except FieldError as exc:
            return (f"{ID}: not drawn as a table, the data does not fit: {exc}",)
        from longpole.plugins.clang import render  # rich stays out of a plain import

        header = ctx.report.header
        text = (
            render.terminal(header, data)
            if ctx.format == "terminal"
            else render.markdown(header, data, ctx.rows)
        )
        ctx.render(ID, text)
        return ()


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


def _sum_phases(summaries: Iterable[TraceSummary]) -> tuple[Phase, ...]:
    sums: dict[str, tuple[int, int]] = {}
    for summary in summaries:
        for phase in summary.phases:
            us, count = sums.get(phase.name, (0, 0))
            sums[phase.name] = (us + phase.us, count + phase.count)
    phases = [Phase(name=name, us=us, count=count) for name, (us, count) in sums.items()]
    phases.sort(key=lambda phase: (-phase.us, phase.name))
    return tuple(phases)


PLUGIN = Clang()
