"""The ``core.terminal`` plugin: the core report sections as plain-text tables.

``longpole export`` with no format option prints the report for a person at a
terminal. This plugin draws the sections of the built-in analyzers for that
``terminal`` format, each in its own fragment: ``core.summary``,
``core.critical_path``, ``core.utilization``, ``core.sizes``, ``core.tests`` and
``core.timeline``. It reads only the report, never the graph, and writes text.

Example: the project of :mod:`longpole.core.graph`, built with clang and
``-ftime-trace``, then analyzed and printed with:

    longpole analyze --store store --plugins 'core.*,clang'
    longpole export --store store --plugins 'core.*,clang'

The report holds a section per analyzer. The one of ``core.critical_path`` has a
chain per session; the build chain starts like this (some fields left out):

    "chains": [{"session": "build", "lower_bound_ms": 201, "span_ms": 292, "links": [
        {"kind": "compile", "target": "util", "weight_ms": 26,
         "name": "util.c", "path": {"root": "source", "path": "util.c"},
         "waited": null},
        {"kind": "link", "target": "util", "weight_ms": 100,
         "name": "libutil.a", "path": {"root": "build", "path": "libutil.a"},
         "waited": {"text": "link libutil.a reads CMakeFiles/util.dir/util.c.o,
                             written by compile util.c", ...}},
        ...

The plugin prints it as a table. Here is an excerpt of the output, with ASCII
lines in place of the box characters and the long reasons cut at ``...``:

    build 2026-12-23_01-04-19.860
    key: 2026-12-23_01-04-19.0711_5ec3bc
    build dir: /private/tmp/lp-demo2/build
    source dir: /private/tmp/lp-demo2/src

    sessions
    session   |   span |   busy | commands | failed
    ----------+--------+--------+----------+-------
    configure | 488 ms | 483 ms |        2 |      0
    build     | 292 ms | 168 ms |        9 |      0
    test      | 270 ms | 256 ms |        2 |      0
    install   |   4 ms |   0 ms |        1 |      0
    ...
    critical path, build: 201 ms lower bound, 69% of the 292 ms span (under /private/tmp/lp-demo2)
    target | kind    |   time | what            | waited because
    -------+---------+--------+-----------------+--------------------------------------------
    util   | compile |  26 ms | src/util.c      |
    util   | link    | 100 ms | build/libutil.a | link libutil.a reads CMakeFiles/util.dir/...
    app    | custom  |   9 ms | build/version.h | app links util (CMakeLists.txt:9 ...
    app    | compile |  29 ms | src/main.c      | compile main.c waits for custom command ...
    app    | link    |  37 ms | build/app       | link app reads CMakeFiles/app.dir/main.c.o...
    ...
    tests: 1 ran, 256 ms in total
    ...
    timeline: 14 commands, 7 actions, 6 waits; `longpole export --perfetto PATH` shows them

The ``clang`` section at the end of the same output is drawn by the ``clang``
plugin, see :mod:`longpole.plugins.clang`.

The rules behind it:

* Paths are shown absolute, joined with the roots of the build. A directory that
  every path of one table shares moves into the table's caption: above,
  ``/private/tmp/lp-demo2`` leaves ``src/util.c`` and ``build/libutil.a``.
* A reason gets the CMake line it came from appended, as ``(CMakeLists.txt:9)``,
  unless its text names that line already, as the custom command's reason does.
* The timeline is for Perfetto, not for reading, so it gets one line of counts.
* A section in a version this plugin does not know is left to the generic tree
  of :mod:`longpole.export` without a word. A section in a known version whose
  data does not fit its shape is left to the tree too, and the plugin says so in
  a warning.
* It needs no other plugin: an analyzer that failed has no section, and the rest
  still draws.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TypeVar

from rich.console import Group, RenderableType
from rich.text import Text

from longpole import __version__, units
from longpole.core.analysis import critical_path as core_critical_path
from longpole.core.analysis import sizes as core_sizes
from longpole.core.analysis import summary as core_summary
from longpole.core.analysis import tests as core_tests
from longpole.core.analysis import timeline as core_timeline
from longpole.core.analysis import utilization as core_utilization
from longpole.jsonfields import FieldError, load_dataclass
from longpole.model import BuildHeader
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, ExportContext
from longpole.run import Frame
from longpole.tables import render, strip_common_dir, table

ID = "core.terminal"

_T = TypeVar("_T")


class CoreTerminal:
    """Plugin that draws the core sections for the terminal.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        formats: The formats this plugin draws.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    formats: tuple[str, ...] = ("terminal",)

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Draw every core section this plugin understands; do nothing for other formats."""
        if ctx.format != "terminal":
            return ()
        warnings = (
            _draw(
                ctx,
                core_summary.ID,
                core_summary.SECTION_VERSION,
                core_summary.SummaryData,
                _summary,
            ),
            _draw(
                ctx,
                core_critical_path.ID,
                core_critical_path.SECTION_VERSION,
                core_critical_path.CriticalPathData,
                _critical_path,
            ),
            _draw(
                ctx,
                core_utilization.ID,
                core_utilization.SECTION_VERSION,
                core_utilization.UtilizationData,
                _utilization,
            ),
            _draw(ctx, core_sizes.ID, core_sizes.SECTION_VERSION, core_sizes.SizesData, _sizes),
            _draw(ctx, core_tests.ID, core_tests.SECTION_VERSION, core_tests.TestsData, _tests),
            _draw(
                ctx,
                core_timeline.ID,
                core_timeline.SECTION_VERSION,
                core_timeline.TimelineData,
                _timeline,
            ),
        )
        return tuple(w for w in warnings if w is not None)


def _draw(
    ctx: ExportContext,
    section_id: str,
    version: int,
    cls: type[_T],
    draw: Callable[[BuildHeader, _T], str],
) -> str | None:
    """Draw one section if the report has it in the version this plugin knows.

    Returns a warning when the data does not fit the section's shape, and then
    draws nothing, so the section is shown as a tree.
    """
    section = ctx.section(section_id)
    if section is None or section.version != version:
        return None
    try:
        data = load_dataclass(cls, section.data)
    except FieldError as exc:
        return f"{section_id}: not drawn as a table, the data does not fit: {exc}"
    ctx.render(section_id, draw(ctx.report.header, data))
    return None


def _shown(header: BuildHeader, path: RootedPath | None, fallback: str) -> str:
    """A path in full, or ``fallback`` for a row that is not one file."""
    return header.absolute(path) if path is not None else fallback


def _under(title: str, prefix: str | None) -> str:
    """A table caption naming the directory its rows were shortened by."""
    return f"{title} (under {prefix})" if prefix else title


def _location(frame: Frame) -> str:
    """Where a CMake command was called: ``CMakeLists.txt:40``."""
    return f"{frame.file.path}:{frame.line}" if frame.line is not None else frame.file.path


def _summary(header: BuildHeader, data: core_summary.SummaryData) -> str:
    """The build, the sessions, the phases, the slowest items and the hints."""
    labels = f"  {', '.join(header.labels)}" if header.labels else ""
    heading = f"build {header.build}{labels}\n" if header.build else f"no build recorded{labels}\n"
    if header.key:
        heading += f"key: {header.key}\n"
    if header.build_dir:
        heading += f"build dir: {header.build_dir}\n"
    if header.source_dir:
        heading += f"source dir: {header.source_dir}\n"
    parts: list[RenderableType] = []
    if data.sessions:
        parts.append(
            table(
                "sessions",
                ("session", "span", "busy", "commands", "failed"),
                [
                    (
                        s.kind,
                        units.duration(s.span_ms),
                        units.duration(s.busy_ms),
                        str(s.command_count),
                        str(s.failed_count),
                    )
                    for s in data.sessions
                ],
                right_aligned=(1, 2, 3, 4),
            )
        )
    if data.phases:
        busy = max(sum(p.total_ms for p in data.phases), 1)
        parts.append(
            table(
                "phases",
                ("phase", "commands", "total", "share"),
                [
                    (
                        p.role,
                        str(p.count),
                        units.duration(p.total_ms),
                        f"{100 * p.total_ms / busy:.0f}%",
                    )
                    for p in data.phases
                ],
                right_aligned=(1, 2, 3),
            )
        )
    for title, entries in (
        ("slowest targets", data.slowest_targets),
        ("slowest sources", data.slowest_sources),
        ("slowest custom commands", data.slowest_custom),
    ):
        if entries:
            parts.append(_entries(header, title, entries))
    for hint in data.hints:
        parts.append(Text(f"hint: {hint}"))
    return heading + ("\n" + _spaced(parts) if parts else "")


def _entries(
    header: BuildHeader, title: str, entries: Sequence[core_summary.Entry]
) -> RenderableType:
    """A slowest-items table with the shared directory folded into the caption."""
    prefix, names = strip_common_dir([_shown(header, e.path, e.name) for e in entries])
    return table(
        _under(title, prefix),
        ("name", "time", "commands", "detail"),
        [
            (name, units.duration(e.total_ms), str(e.count), e.detail)
            for name, e in zip(names, entries, strict=True)
        ],
        right_aligned=(1, 2),
    )


def _critical_path(header: BuildHeader, data: core_critical_path.CriticalPathData) -> str:
    """One table per chain, with why each link waited, or the reason there is no chain."""
    if data.unavailable is not None:
        return render(Text(f"critical path: {data.unavailable}"))
    parts: list[RenderableType] = []
    for chain in data.chains:
        prefix, names = strip_common_dir([_shown(header, k.path, k.name) for k in chain.links])
        caption = (
            f"critical path, {chain.session}: {units.duration(chain.lower_bound_ms)} lower bound, "
            f"{chain.share:.0%} of the {units.duration(chain.span_ms)} span"
        )
        parts.append(
            table(
                _under(caption, prefix),
                ("target", "kind", "time", "what", "waited because"),
                [
                    (
                        link.target or "",
                        link.kind,
                        units.duration(link.weight_ms),
                        name,
                        _because(link),
                    )
                    for link, name in zip(chain.links, names, strict=True)
                ],
                right_aligned=(2,),
            )
        )
    if data.unattributed:
        parts.append(
            table(
                "custom commands outside any target (not on the path)",
                ("outputs", "time"),
                [(u.name, units.duration(u.duration_ms)) for u in data.unattributed],
                right_aligned=(1,),
            )
        )
    return _spaced(parts)


def _because(link: core_critical_path.Link) -> str:
    """The reason a link waited, with the CMake line that declared it when the text lacks it."""
    if link.waited is None:
        return ""
    text = link.waited.text
    if link.waited.at and _location(link.waited.at[0]) not in text:
        text += f" ({_location(link.waited.at[0])})"
    return text


def _utilization(_: BuildHeader, data: core_utilization.UtilizationData) -> str:
    """Parallelism of each session in three lines."""
    lines: list[str] = []
    for s in data.sessions:
        cores = f" of {s.cpu_count} cores" if s.cpu_count is not None else ""
        lines.append(
            f"parallelism, {s.kind}: peak {s.peak_parallelism}{cores}, "
            f"average {s.average_parallelism:.1f}\n"
            f"active {units.duration(s.active_ms)}, idle {units.duration(s.idle_ms)}, "
            f"single-command tail {units.duration(s.tail_ms)} ({s.tail_share:.0%})\n"
            f"{s.recommendation}"
        )
    return "\n\n".join(lines) + "\n" if lines else "parallelism: nothing ran\n"


def _sizes(header: BuildHeader, data: core_sizes.SizesData) -> str:
    """A total line, the kinds, and the largest files."""
    if not data.by_kind:
        return "artifacts: none recorded\n"
    count = sum(total.count for total in data.by_kind)
    parts: list[RenderableType] = [
        table(
            f"artifacts: {units.size(data.total_bytes)} in {count} files",
            ("kind", "files", "size"),
            [(t.kind, str(t.count), units.size(t.total_bytes)) for t in data.by_kind],
            right_aligned=(1, 2),
        )
    ]
    if data.largest:
        prefix, names = strip_common_dir([header.absolute(a.path) for a in data.largest])
        parts.append(
            table(
                _under("largest artifacts", prefix),
                ("path", "size", "kind", "target"),
                [
                    (name, units.size(a.size_bytes), a.kind, a.target or "")
                    for name, a in zip(names, data.largest, strict=True)
                ],
                right_aligned=(1,),
            )
        )
    return _spaced(parts)


def _tests(header: BuildHeader, data: core_tests.TestsData) -> str:
    """How many tests ran and failed, the slowest, the failures and the ones never run."""
    failed = f", {data.failed} failed" if data.failed else ""
    parts: list[RenderableType] = [
        Text(f"tests: {data.count} ran{failed}, {units.duration(data.total_ms)} in total")
    ]
    for title, results in (("slowest tests", data.slowest), ("failed tests", data.failures)):
        if results:
            parts.append(_results(header, title, results))
    if data.not_run:
        parts.append(Text(f"listed but not run: {', '.join(data.not_run)}"))
    return _spaced(parts)


def _results(
    header: BuildHeader, title: str, results: Sequence[core_tests.TestResult]
) -> RenderableType:
    """A table of tests with where each was defined."""
    return table(
        title,
        ("name", "time", "runs", "result", "target", "defined at"),
        [
            (
                r.name,
                units.duration(r.total_ms),
                str(r.runs),
                "passed" if r.passed else ("failed" if r.passed is False else "unknown"),
                r.target or "",
                f"{header.absolute(r.defined_at.file)}:{r.defined_at.line}"
                if r.defined_at and r.defined_at.line is not None
                else "",
            )
            for r in results
        ],
        right_aligned=(1, 2),
    )


def _timeline(_: BuildHeader, data: core_timeline.TimelineData) -> str:
    """One line: the timeline is for Perfetto, not for reading."""
    sessions = data.sessions
    commands = sum(len(s.commands) for s in sessions)
    actions = sum(len(s.actions) for s in sessions)
    waits = sum(len(s.waits) for s in sessions)
    return (
        f"timeline: {commands} commands, {actions} actions, {waits} waits; "
        f"`longpole export --perfetto PATH` shows them\n"
    )


def _spaced(parts: Sequence[RenderableType]) -> str:
    """Render the parts with an empty line between them."""
    spaced: list[RenderableType] = []
    for part in parts:
        if spaced:
            spaced.append(Text(""))
        spaced.append(part)
    return render(Group(*spaced)) if spaced else ""


PLUGIN = CoreTerminal()
"""The core.terminal plugin."""
