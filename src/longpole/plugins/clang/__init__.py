"""The ``clang`` plugin: where Clang spends its compile time, from ``-ftime-trace``.

It is not built in: select it with ``--plugins "core.*,clang"``. CMake attaches
the trace of a compile only when the project passes ``-ftime-trace`` to Clang
and CMake is 4.4 or newer; see ``docs/cmake-behaviors.md``.

Enrich reads the traces that ``core.cmake`` attached and writes:

- ``ext["clang"]`` on each compile action: the compiler, frontend, backend and
  include totals, and every phase;
- a ``clang.header`` node for each header, shared by all compiles;
- a ``clang.includes`` edge from a compile action to each header it included,
  with the time of that header in that compile. There are no edges between
  headers: which header pulls in which differs from compile to compile
  because of include guards.

All times are integer microseconds, as in the trace; a header that costs
under a millisecond is the common case. The ``clang.includes`` edges have a
type of their own so that no core stage takes them for a dependency.

A trace that cannot be used is a warning, not a failure: the plugin fails
only on its own bugs.

Analyze writes the ``clang`` section: headers ranked by their inclusive time
added up over all compiles, the most expensive compiles, and the phases added
up. The inclusive times of different headers overlap, because a header that
includes another holds its time, so the column must not be summed; the self
time is the one that adds up.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import PurePosixPath

from longpole import __version__
from longpole.enriched import ActionNode, PluginNode, Reason
from longpole.jsonfields import FieldError, load_dataclass
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext, EnrichContext, ExportContext
from longpole.plugins.clang.trace import Include, Phase, summarize
from longpole.run import Attachment, Command

ID = "clang"

TRACE_KIND = "cmake-compile-trace"
"""Attachment kind ``core.cmake`` gives to a compile trace; it says where the file is from."""

SECTION_VERSION = 1
"""Format version of the section data."""

NO_TRACES_HINT = (
    "no compile traces: pass -ftime-trace to Clang (for example in CMAKE_CXX_FLAGS) "
    "with CMake 4.4 or newer; `longpole enable` already asks for compileTrace"
)
NOT_ENRICHED_HINT = (
    'clang did not run at enrich: select it there too, for example --plugins "core.*,clang"'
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
    """What enrich wrote in ``ext["clang"]`` of a compile action."""

    attachment: str
    compiler_us: int | None
    frontend_us: int | None
    backend_us: int | None
    headers_us: int | None
    headers: int
    phases: tuple[Phase, ...]


@dataclass(frozen=True, kw_only=True)
class _EdgeExt:
    """What enrich wrote in ``ext["clang"]`` of an include edge."""

    us: int
    self_us: int
    count: int


class Clang:
    """Plugin that reads ``-ftime-trace`` documents attached to compile actions.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first; the compile actions come from them.
        formats: The formats the export hook draws.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ("core.actions",)
    formats: tuple[str, ...] = ("terminal", "markdown")

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Write the phases of each traced compile, its headers and the include edges."""
        by_command: dict[str, ActionNode] = {}
        for node in ctx.nodes("action"):
            if isinstance(node, ActionNode) and node.kind == "compile":
                for command_id in node.commands:
                    by_command[command_id] = node
        commands = {command.id: command for command in ctx.run.commands}
        # Many compiles include the same headers, and rooting was a third of enrich time.
        rooted = lru_cache(maxsize=None)(ctx.roots.rooted)
        warnings: list[str] = []
        traced: set[str] = set()
        for attachment in ctx.attachments(TRACE_KIND):
            action = by_command.get(attachment.command or "")
            if action is None:
                warnings.append(f"trace {attachment.id} belongs to no compile action, skipped")
            elif action.id in traced:
                warnings.append(
                    f"{action.id} has more than one trace; kept the first, skipped {attachment.id}"
                )
            elif self._enrich_one(
                ctx, attachment, action, commands[attachment.command or ""], rooted, warnings
            ):
                traced.add(action.id)
        return tuple(warnings)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Rank the headers and compiles by the time the traces measured.

        Without a record of this plugin in the enrich stage the section says to
        select it there; when enrich failed, there is no section.
        """
        warnings: list[str] = []
        enrich_record = next((p for p in ctx.enriched.plugins if p.id == ID), None)
        if enrich_record is None:
            warnings.append(f"{ID} did not run at enrich; its section has no traces")
        elif enrich_record.status != "ok":
            reason = enrich_record.message or enrich_record.status
            return (f"{ID} enrich {enrich_record.status}: {reason}; no section",)
        traced: dict[str, _ActionExt] = {}
        sources: dict[str, RootedPath | None] = {}
        untraced = 0
        for node in ctx.nodes("action"):
            if not isinstance(node, ActionNode) or node.kind != "compile":
                continue
            data = ctx.ext(node.id).get(ID)
            if data is None:
                untraced += 1
                continue
            traced[node.id] = load_dataclass(_ActionExt, data)
            sources[node.id] = node.source
        # Per header: (total, self, compiles, max, action of max).
        sums: dict[str, tuple[int, int, int, int, str]] = {}
        for edge in ctx.edges(INCLUDES_EDGE):
            cost = load_dataclass(_EdgeExt, ctx.ext(edge)[ID])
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
        if enrich_record is None:
            hints.append(NOT_ENRICHED_HINT)
        elif not traced:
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
        return tuple(warnings)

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

        run = ctx.report.run
        text = (
            render.terminal(run, data)
            if ctx.format == "terminal"
            else render.markdown(run, data, ctx.rows)
        )
        ctx.render(ID, text)
        return ()

    def _enrich_one(
        self,
        ctx: EnrichContext,
        attachment: Attachment,
        action: ActionNode,
        command: Command,
        rooted: Callable[..., RootedPath],
        warnings: list[str],
    ) -> bool:
        """Add one trace to the graph; say whether it was used."""
        try:
            document = json.loads(ctx.attachment_path(attachment.id).read_text(encoding="utf-8"))
            summary = summarize(document)
        except (OSError, ValueError, OverflowError, RecursionError) as exc:
            # a pruned file, bad JSON, another format, a number or nesting no one can read
            warnings.append(f"trace {attachment.id} skipped: {exc}")
            return False
        base = ctx.run.run.absolute(command.working_dir)
        costs: dict[RootedPath, Include] = {}
        for include in summary.includes:
            try:
                place = rooted(include.path, base=base)
            except ValueError:  # a relative path, and the compile has no directory to join it to
                warnings.append(
                    f"{attachment.id}: header {include.path} skipped, no base directory"
                )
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
                "attachment": attachment.id,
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
                    facts=(f"attachment:{attachment.id}", f"command:{command.id}"),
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
