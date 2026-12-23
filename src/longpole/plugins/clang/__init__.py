"""The ``clang`` plugin: where Clang spends its compile time, from ``-ftime-trace``.

It is not built in: select it with ``--plugins "core.*,clang"``. CMake stores
the trace of a compile only when the project passes ``-ftime-trace`` to Clang
and CMake is 4.4 or newer; see ``docs/cmake-behaviors.md``.

It reads the compile actions of ``core.actions`` and the trace of each compile
command (``Command.trace``), and writes:

- ``ext["clang"]`` on each compile action: the compiler, frontend, backend and
  include totals, and every phase;
- a ``clang.header`` node for each header, shared by all compiles;
- a ``clang.includes`` edge from a compile action to each header it included,
  with the time of that header in that compile;
- the ``clang`` section, and the terminal and Markdown tables of that section
  (see :mod:`longpole.plugins.clang.render`).

Example: the project of :mod:`longpole.plugins.core_actions` with a custom command
that generates version.h, which main.c includes:

    src/CMakeLists.txt
        add_custom_command(OUTPUT version.h ...)
        add_library(util STATIC util.c)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
        target_include_directories(app PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
    src/main.c
        #include "version.h"
        ...

built and measured as in that module, with clang and with ``-ftime-trace
-ftime-trace-granularity=0`` in ``CMAKE_C_FLAGS`` so that the trace keeps every
event, then analyzed and printed with:

    longpole analyze --store store --plugins 'core.*,clang'
    longpole export --store store --plugins 'core.*,clang'

Before the plugin, the graph has the two compile actions, and the run has a
trace for each compile command. ``@6890...`` is the File API id of the ``src``
directory, shortened:

    compile:util::@6890...:source:util.c  commands build:1
    compile:app::@6890...:source:main.c   commands build:7

    trace of build:7, main.c-83ce...json (140 events), among them:
        {"name": "Source", "ph": "b", "ts": 1175, "args": {"detail": ".../build/version.h"}}
        {"name": "Source", "ph": "e", "ts": 1178}
        {"name": "Total ExecuteCompiler", "ph": "X", "dur": 2654}
        {"name": "Total Frontend", "ph": "X", "dur": 550}
        {"name": "Total Backend", "ph": "X", "dur": 972}
        {"name": "Total Source", "ph": "X", "dur": 4}

After it, each compile action has ``ext["clang"]``, and main.c has an edge to
the one header it included:

    compile:app::@6890...:source:main.c
    |   ext {"compiler_us": 2654, "frontend_us": 550, "backend_us": 972, "headers_us": 4,
    |        "headers": 1, "phases": [{"name": "Optimizer", "us": 377, "count": 1}, ...]}
    `-- --clang.includes-->  clang.header:build:version.h
            reason "compiling main.c spent 0.0 ms in version.h (-ftime-trace)"
            fact command:build:7, ext {"us": 3, "self_us": 3, "count": 1}

    compile:util::@6890...:source:util.c
        ext {"compiler_us": 2418, "frontend_us": 404, "backend_us": 918, "headers_us": 2,
             "headers": 0, "phases": [...]}

The ``clang.header`` node holds only the header's path, ``{"root": "build",
"path": "version.h"}``. The section ranks what the graph holds, and the export
prints it (box characters drawn as ASCII, phases cut at ``...``):

    clang: 2 compiles traced, 0 without a trace.

    most expensive headers
    header                                     |  total |   self | compiles |    max
    -------------------------------------------+--------+--------+----------+-------
    /private/tmp/lp-demo2-d/g0/build/version.h | 0.0 ms | 0.0 ms |        1 | 0.0 ms

    Inclusive times of different headers overlap, because a header holds the time of the headers it
    includes; do not add that column up. Self time adds up.

    slowest compiles
    compile                               |  total | frontend | backend | includes
    --------------------------------------+--------+----------+---------+---------
    /private/tmp/lp-demo2-d/g0/src/main.c | 2.7 ms |   0.6 ms |  1.0 ms |   0.0 ms
    /private/tmp/lp-demo2-d/g0/src/util.c | 2.4 ms |   0.4 ms |  0.9 ms |   0.0 ms

    phases: Optimizer 0.8 ms, ModuleToFunctionPassAdaptor 0.7 ms, ...

With the default granularity of 500 us, as in ``-DCMAKE_C_FLAGS=-ftime-trace``
alone, the 3 us of version.h is not written to the trace. The same project then
gives no header node and no edge, and the section has the hint "the traces
report include time but hold no include events: lower -ftime-trace-granularity
(the default is 500 us)".

The rules behind it:

* There are no edges between headers: which header pulls in which differs from
  compile to compile because of include guards.
* The ``clang.includes`` edges have a type of their own so that no core plugin
  takes them for a dependency.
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
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from longpole import __version__
from longpole.graphtypes import ActionNode, PluginNode, Reason
from longpole.jsonfields import FieldError, load_dataclass
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext, ExportContext
from longpole.plugins.clang.trace import Include, Phase, summarize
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

HEADER_TYPE = f"{ID}.header"
INCLUDES_EDGE = f"{ID}.includes"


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
class _ActionExt:
    """What the plugin writes in ``ext["clang"]`` of a compile action."""

    compiler_us: int | None
    frontend_us: int | None
    backend_us: int | None
    headers_us: int | None
    headers: int
    phases: tuple[Phase, ...]


@dataclass(frozen=True, kw_only=True)
class _EdgeExt:
    """What the plugin writes in ``ext["clang"]`` of an include edge."""

    us: int
    self_us: int
    count: int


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
    reads: tuple[str, ...] = ("action", "clang.header", "clang.includes", "ext:clang")
    writes: tuple[str, ...] = ("clang.header", "clang.includes", "ext:clang", "section:clang")
    formats: tuple[str, ...] = ("terminal", "markdown")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add what the traces measured to the graph, then rank headers and compiles by it."""
        warnings = self._add_traces(ctx)
        self._write_section(ctx)
        return warnings

    def _add_traces(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Write the phases of each traced compile, its headers and the include edges."""
        by_command: dict[str, ActionNode] = {}
        for node in ctx.nodes("action"):
            if isinstance(node, ActionNode) and node.kind == "compile":
                for command_id in node.commands:
                    by_command[command_id] = node
        # Many compiles include the same headers, and rooting them was a third of the trace work.
        rooted = lru_cache(maxsize=None)(ctx.run.roots.rooted)
        warnings: list[str] = []
        traced: set[str] = set()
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
            elif self._add_trace(ctx, command.trace, action, command, rooted, warnings):
                traced.add(action.id)
        return tuple(warnings)

    def _write_section(self, ctx: AnalyzeContext) -> None:
        """Rank the headers and compiles by the time the traces measured."""
        traced: dict[str, _ActionExt] = {}
        sources: dict[str, RootedPath | None] = {}
        untraced = 0
        for node in ctx.nodes("action"):
            if not isinstance(node, ActionNode) or node.kind != "compile":
                continue
            data = ctx.ext(node.id, ID)
            if data is None:
                untraced += 1
                continue
            traced[node.id] = load_dataclass(_ActionExt, data)
            sources[node.id] = node.source
        # Per header: (total, self, compiles, max, action of max).
        sums: dict[str, tuple[int, int, int, int, str]] = {}
        for edge in ctx.edges(INCLUDES_EDGE):
            cost = load_dataclass(_EdgeExt, ctx.ext(edge, ID))
            us, self_us = cost.us, cost.self_us
            total, own, tus, top, worst = sums.get(edge.target, (0, 0, 0, -1, ""))
            if us > top or (us == top and edge.source < worst):
                top, worst = us, edge.source
            sums[edge.target] = (total + us, own + self_us, tus + 1, top, worst)
        headers = [
            HeaderCost(
                path=_header_path(ctx, header),
                total_us=total,
                self_us=own,
                tus=tus,
                max_us=top,
                worst=worst,
            )
            for header, (total, own, tus, top, worst) in sums.items()
        ]
        headers.sort(key=lambda h: (-h.total_us, h.path.root, h.path.path))
        compiles = [
            CompileCost(
                action=action,
                source=sources[action],
                compiler_us=data.compiler_us,
                frontend_us=data.frontend_us,
                backend_us=data.backend_us,
                headers_us=data.headers_us,
            )
            for action, data in traced.items()
        ]
        compiles.sort(key=lambda c: (-(c.compiler_us or 0), c.action))
        hints: list[str] = []
        if not traced:
            hints.append(NO_TRACES_HINT)
        elif not headers and any(data.headers_us for data in traced.values()):
            # Without Total Source time, the compiles may simply be C files with no includes.
            hints.append(NO_HEADERS_HINT)
        ctx.set_section(
            ClangSection(
                traced=len(traced),
                untraced=untraced,
                headers=tuple(headers[: ctx.top]),
                compiles=tuple(compiles[: ctx.top]),
                phases=_sum_phases(traced.values())[: ctx.top],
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

    def _add_trace(
        self,
        ctx: AnalyzeContext,
        trace: Path,
        action: ActionNode,
        command: Command,
        rooted: Callable[..., RootedPath],
        warnings: list[str],
    ) -> bool:
        """Add one trace to the graph; say whether it was used."""
        try:
            document = json.loads(trace.read_text(encoding="utf-8"))
            summary = summarize(document)
        except (OSError, ValueError, OverflowError, RecursionError) as exc:
            # a pruned file, bad JSON, another format, a number or nesting no one can read
            warnings.append(f"trace of {command.id} skipped: {exc}")
            return False
        base = ctx.run.header.absolute(command.working_dir)
        costs: dict[RootedPath, Include] = {}
        for include in summary.includes:
            try:
                place = rooted(include.path, base=base)
            except ValueError:  # a relative path, and the compile has no directory to join it to
                warnings.append(f"{command.id}: header {include.path} skipped, no base directory")
                continue
            seen = costs.get(place)
            costs[place] = (
                include
                if seen is None
                else Include(
                    path=place.path,
                    us=seen.us + include.us,
                    self_us=seen.self_us + include.self_us,
                    count=seen.count + include.count,
                )
            )
        ctx.set_ext(
            action.id,
            {
                "compiler_us": summary.compiler_us,
                "frontend_us": summary.frontend_us,
                "backend_us": summary.backend_us,
                "headers_us": summary.headers_us,
                "headers": len(costs),
                "phases": [asdict(phase) for phase in summary.phases],
            },
        )
        compiling = action.source.path if action.source else action.id
        for path, include in costs.items():
            header = f"{HEADER_TYPE}:{path.root}:{path.path}"
            if ctx.node(header) is None:
                ctx.add_node(PluginNode(id=header, type=HEADER_TYPE, attrs={"path": asdict(path)}))
            edge = ctx.add_edge(
                INCLUDES_EDGE,
                action.id,
                header,
                origin="measured",
                reason=Reason(
                    text=(
                        f"compiling {compiling} spent {include.us / 1000:.1f} ms "
                        f"in {PurePosixPath(path.path).name} (-ftime-trace)"
                    ),
                    facts=(f"command:{command.id}",),
                ),
            )
            ctx.set_ext(
                edge, {"us": include.us, "self_us": include.self_us, "count": include.count}
            )
        return True


def _header_path(ctx: AnalyzeContext, header: str) -> RootedPath:
    node = ctx.node(header)
    assert isinstance(node, PluginNode)
    return load_dataclass(RootedPath, node.attrs["path"])


def _sum_phases(actions: Iterable[_ActionExt]) -> tuple[Phase, ...]:
    sums: dict[str, tuple[int, int]] = {}
    for data in actions:
        for phase in data.phases:
            us, count = sums.get(phase.name, (0, 0))
            sums[phase.name] = (us + phase.us, count + phase.count)
    phases = [Phase(name=name, us=us, count=count) for name, (us, count) in sums.items()]
    phases.sort(key=lambda phase: (-phase.us, phase.name))
    return tuple(phases)


PLUGIN = Clang()
