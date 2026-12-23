"""The ``core.markdown`` plugin: the core report sections as a Markdown snapshot.

``longpole export --markdown PATH`` writes the report for a CI job summary or a
check run. GitHub renders both as Markdown with tables, collapsible
``<details>`` blocks and Mermaid diagrams. This plugin draws the sections of the
built-in analyzers for that ``markdown`` format: ``core.summary``,
``core.critical_path``, ``core.utilization``, ``core.sizes``, ``core.tests`` and
``core.timeline``. It reads only the report, never the graph. The snapshot leads
with the numbers that decide whether to look further, draws each critical path as
a Gantt chart, and folds the long tables away.

Example: the project of :mod:`longpole.core.graph`, built with clang and
``-ftime-trace``, then analyzed and written with:

    longpole analyze --store store --plugins 'core.*,clang'
    longpole export --store store --plugins 'core.*,clang' --markdown summary.md

The report holds a section per analyzer; the build chain of
``core.critical_path`` has five links, from ``util.c`` (26 ms) to ``app``
(37 ms). The plugin writes this, shortened at ``...`` and with one long line
wrapped:

    ## longpole: build `2026-12-23_01-04-19.860`

    `/private/tmp/lp-demo2/build`

    **1.1 s** in sessions / 907 ms busy / 14 commands / critical path 256 ms (95% of the test span)

    | session | span | busy | commands | failed |
    |---|---|---|---|---|
    | configure | 488 ms | 483 ms | 2 | 0 |
    | build | 292 ms | 168 ms | 9 | 0 |
    ...
    <details><summary>Slowest targets</summary>

    | name | time | commands | detail |
    |---|---|---|---|
    | `util` | 93 ms | 5 | 1 compile, 4 link |
    | `app` | 75 ms | 3 | 1 custom, 1 compile, 1 link |

    </details>
    ...
    ### Critical path

    **build**: 201 ms lower bound, 69% of the 292 ms span. The session cannot finish
    faster than this chain without changing what depends on what.

    ```mermaid
    gantt
        dateFormat x
        axisFormat %M:%S
        section build
        util compile (26 ms) :t0, 0, 26
        util link (100 ms) :t1, 26, 126
        app custom (9 ms) :t2, 126, 135
        app compile (29 ms) :t3, 135, 164
        app link (37 ms) :t4, 164, 201
    ```

    | target | kind | time | what | waited because |
    |---|---|---|---|---|
    | `util` | compile | 26 ms | `/private/tmp/lp-demo2/src/util.c` |  |
    | `util` | link | 100 ms | `/private/tmp/lp-demo2/build/libutil.a` | link libutil.a reads ... |
    ...
    _Timeline: 14 commands, 7 actions, 6 waits; `longpole export --perfetto PATH` shows them._

The headline separates its parts with a middle dot (U+00B7), written as ``/`` above.
The ``clang`` section after the timeline line is drawn by the ``clang`` plugin, see
:mod:`longpole.plugins.clang`.

The rules behind it:

* The headline adds up the sessions and names the longest critical path of any
  session. Here that is the test chain, 256 ms, longer than the build chain.
* Each chain is a Gantt chart of its links end to end at their model times, then a
  table. Mermaid reads ``dateFormat x`` as milliseconds, so the bars start at 0. A
  colon, comma, semicolon or ``#`` in a bar's label becomes a space, since Mermaid
  would misread it.
* Paths are shown absolute, joined with the roots of the build.
* Size: a job summary is capped at about a megabyte, which the export stage's
  default budget fits; a check run's text is capped at 65,535 characters and needs
  a smaller budget. ``ctx.rows`` limits the rows of every table; when it is 0 the
  folded blocks are left out. The export stage lowers it until the whole document
  fits.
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

from longpole import __version__, units
from longpole.core.analysis import critical_path as core_critical_path
from longpole.core.analysis import sizes as core_sizes
from longpole.core.analysis import summary as core_summary
from longpole.core.analysis import tests as core_tests
from longpole.core.analysis import timeline as core_timeline
from longpole.core.analysis import utilization as core_utilization
from longpole.jsonfields import FieldError, load_dataclass
from longpole.markdown import folded, table
from longpole.model import BuildHeader
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, ExportContext

ID = "core.markdown"

_T = TypeVar("_T")


class CoreMarkdown:
    """Plugin that draws the core sections for the ``markdown`` format.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        formats: The formats this plugin draws.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    formats: tuple[str, ...] = ("markdown",)

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Draw every core section this plugin understands; do nothing for other formats."""
        if ctx.format != "markdown":
            return ()
        rows = ctx.rows
        header = ctx.report.header
        path = _load(ctx, core_critical_path.ID, core_critical_path.SECTION_VERSION, _PATH)
        warnings = (
            _draw(
                ctx,
                core_summary.ID,
                core_summary.SECTION_VERSION,
                core_summary.SummaryData,
                lambda data: _summary(header, data, path, rows),
            ),
            _draw(
                ctx,
                core_critical_path.ID,
                core_critical_path.SECTION_VERSION,
                _PATH,
                lambda data: _critical_path(header, data, rows),
            ),
            _draw(
                ctx,
                core_utilization.ID,
                core_utilization.SECTION_VERSION,
                core_utilization.UtilizationData,
                _utilization,
            ),
            _draw(
                ctx,
                core_sizes.ID,
                core_sizes.SECTION_VERSION,
                core_sizes.SizesData,
                lambda data: _sizes(header, data, rows),
            ),
            _draw(
                ctx,
                core_tests.ID,
                core_tests.SECTION_VERSION,
                core_tests.TestsData,
                lambda data: _tests(header, data, rows),
            ),
            _draw(
                ctx,
                core_timeline.ID,
                core_timeline.SECTION_VERSION,
                core_timeline.TimelineData,
                _timeline,
            ),
        )
        return tuple(w for w in warnings if w is not None)


_PATH = core_critical_path.CriticalPathData


def _load(ctx: ExportContext, section_id: str, version: int, cls: type[_T]) -> _T | None:
    """The data of a section in the version this plugin knows, or ``None``."""
    section = ctx.section(section_id)
    if section is None or section.version != version:
        return None
    try:
        return load_dataclass(cls, section.data)
    except FieldError:
        return None


def _draw(
    ctx: ExportContext,
    section_id: str,
    version: int,
    cls: type[_T],
    draw: Callable[[_T], str],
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
        return f"{section_id}: not drawn as Markdown, the data does not fit: {exc}"
    ctx.render(section_id, draw(data))
    return None


def _shown(header: BuildHeader, path: RootedPath | None, fallback: str) -> str:
    """A path in full, or ``fallback`` for a row that is not one file."""
    return header.absolute(path) if path is not None else fallback


def _summary(
    header: BuildHeader,
    data: core_summary.SummaryData,
    path: core_critical_path.CriticalPathData | None,
    rows: int | None,
) -> str:
    """The title, the headline, the phases, then the slowest items folded away."""
    heading = f"build `{header.build}`" if header.build else "no build recorded"
    lines = [f"## longpole: {heading}", ""]
    if header.build_dir:
        lines.extend([f"`{header.build_dir}`", ""])
    lines.extend([_headline(data, path), ""])
    for hint in data.hints:
        lines.extend([f"> {hint}", ""])
    if data.sessions:
        lines.extend(
            table(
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
            )
        )
        lines.append("")
    if data.phases:
        busy = max(sum(p.total_ms for p in data.phases), 1)
        lines.extend(
            table(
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
            )
        )
        lines.append("")
    if rows != 0:
        for title, entries in (
            ("Slowest targets", data.slowest_targets),
            ("Slowest sources", data.slowest_sources),
            ("Slowest custom commands", data.slowest_custom),
        ):
            if entries:
                lines.extend(_entries(header, title, entries[:rows]))
    return "\n".join(lines)


def _headline(
    data: core_summary.SummaryData, path: core_critical_path.CriticalPathData | None
) -> str:
    """The one line that says whether to read on."""
    span = sum(s.span_ms for s in data.sessions)
    busy = sum(s.busy_ms for s in data.sessions)
    commands = sum(s.command_count for s in data.sessions)
    failed = sum(s.failed_count for s in data.sessions)
    pieces = [
        f"**{units.duration(span)}** in sessions",
        f"{units.duration(busy)} busy",
        f"{commands} commands" + (f" ({failed} failed)" if failed else ""),
    ]
    if path is not None and path.chains:
        longest = max(path.chains, key=lambda chain: chain.lower_bound_ms)
        pieces.append(
            f"critical path {units.duration(longest.lower_bound_ms)} "
            f"({longest.share:.0%} of the {longest.session} span)"
        )
    return " · ".join(pieces)


def _entries(header: BuildHeader, title: str, entries: Sequence[core_summary.Entry]) -> list[str]:
    """A ranked table inside a collapsible block."""
    rows = [
        (
            f"`{_shown(header, e.path, e.name)}`",
            units.duration(e.total_ms),
            str(e.count),
            e.detail,
        )
        for e in entries
    ]
    return folded(title, table(("name", "time", "commands", "detail"), rows))


def _critical_path(
    header: BuildHeader, data: core_critical_path.CriticalPathData, rows: int | None
) -> str:
    """Each chain as a Gantt chart plus its table, or the reason there is none."""
    lines = ["### Critical path", ""]
    if data.unavailable is not None:
        reason = data.unavailable
        return "\n".join([*lines, reason[:1].upper() + reason[1:] + ".", ""])
    for chain in data.chains:
        lines.extend(
            [
                f"**{chain.session}**: {units.duration(chain.lower_bound_ms)} lower bound, "
                f"{chain.share:.0%} of the {units.duration(chain.span_ms)} span. The session "
                "cannot finish faster than this chain without changing what depends on what.",
                "",
                *_gantt(chain),
                "",
                *table(
                    ("target", "kind", "time", "what", "waited because"),
                    [
                        (
                            f"`{link.target}`" if link.target else "",
                            link.kind,
                            units.duration(link.weight_ms),
                            f"`{_shown(header, link.path, link.name)}`",
                            link.waited.text if link.waited else "",
                        )
                        for link in chain.links
                    ],
                ),
                "",
            ]
        )
    if data.unattributed and rows != 0:
        lines.extend(
            folded(
                "Custom commands outside any target",
                table(
                    ("outputs", "time"),
                    [
                        (f"`{u.name}`", units.duration(u.duration_ms))
                        for u in data.unattributed[:rows]
                    ],
                ),
            )
        )
    return "\n".join(lines)


def _gantt(chain: core_critical_path.Chain) -> list[str]:
    """Draw the chain as a Mermaid Gantt chart, one bar per link, end to end.

    Mermaid reads ``dateFormat x`` as milliseconds since the epoch; the bars sit
    at the links' model times, which start at zero, and the axis shows minutes
    and seconds.
    """
    lines = [
        "```mermaid",
        "gantt",
        "    dateFormat x",
        "    axisFormat %M:%S",
        f"    section {chain.session}",
    ]
    for index, link in enumerate(chain.links):
        subject = link.name if link.kind == "test" else link.target or link.name
        label = f"{subject} {link.kind} ({units.duration(link.weight_ms)})"
        # Mermaid ends a task title at a colon, and a comma or semicolon confuses its parser.
        for mark in ":,;#":
            label = label.replace(mark, " ")
        lines.append(
            f"    {label} :t{index}, {link.model_start_ms}, {link.model_start_ms + link.weight_ms}"
        )
    lines.append("```")
    return lines


def _utilization(data: core_utilization.UtilizationData) -> str:
    """Three sentences on the parallelism of each session."""
    lines = ["### Parallelism", ""]
    if not data.sessions:
        return "\n".join([*lines, "Nothing ran.", ""])
    for s in data.sessions:
        cores = f" of {s.cpu_count} cores" if s.cpu_count is not None else ""
        lines.extend(
            [
                f"**{s.kind}**: peak {s.peak_parallelism}{cores}, average "
                f"{s.average_parallelism:.1f}. Active {units.duration(s.active_ms)}, idle "
                f"{units.duration(s.idle_ms)}, single-command tail {units.duration(s.tail_ms)} "
                f"({s.tail_share:.0%}). {s.recommendation}",
                "",
            ]
        )
    return "\n".join(lines)


def _sizes(header: BuildHeader, data: core_sizes.SizesData, rows: int | None) -> str:
    """Artifact sizes by kind, with the largest files folded away."""
    lines = ["### Artifacts", ""]
    if not data.by_kind:
        return "\n".join([*lines, "No artifact sizes were recorded.", ""])
    count = sum(total.count for total in data.by_kind)
    lines.extend([f"{units.size(data.total_bytes)} in {count} files.", ""])
    lines.extend(
        table(
            ("kind", "files", "size"),
            [(t.kind, str(t.count), units.size(t.total_bytes)) for t in data.by_kind],
        )
    )
    lines.append("")
    if data.largest and rows != 0:
        lines.extend(
            folded(
                "Largest artifacts",
                table(
                    ("path", "size", "kind", "target"),
                    [
                        (
                            f"`{header.absolute(a.path)}`",
                            units.size(a.size_bytes),
                            a.kind,
                            f"`{a.target}`" if a.target else "",
                        )
                        for a in data.largest[:rows]
                    ],
                ),
            )
        )
    return "\n".join(lines)


def _tests(header: BuildHeader, data: core_tests.TestsData, rows: int | None) -> str:
    """How many tests ran and failed, with the slowest and the failures folded away."""
    failed = f", {data.failed} failed" if data.failed else ""
    lines = [
        "### Tests",
        "",
        f"{data.count} ran{failed}, {units.duration(data.total_ms)} in total.",
        "",
    ]
    if rows != 0:
        for title, results in (("Slowest tests", data.slowest), ("Failed tests", data.failures)):
            if results:
                lines.extend(folded(title, _results(header, results[:rows])))
        if data.not_run:
            lines.extend(
                [f"Listed but not run: {', '.join(f'`{name}`' for name in data.not_run)}.", ""]
            )
    return "\n".join(lines)


def _results(header: BuildHeader, results: Sequence[core_tests.TestResult]) -> list[str]:
    """A table of tests with where each was defined."""
    return table(
        ("name", "time", "runs", "result", "target", "defined at"),
        [
            (
                f"`{r.name}`",
                units.duration(r.total_ms),
                str(r.runs),
                "passed" if r.passed else ("failed" if r.passed is False else "unknown"),
                f"`{r.target}`" if r.target else "",
                f"`{header.absolute(r.defined_at.file)}:{r.defined_at.line}`"
                if r.defined_at and r.defined_at.line is not None
                else "",
            )
            for r in results
        ],
    )


def _timeline(data: core_timeline.TimelineData) -> str:
    """One line: the timeline is for Perfetto, not for reading."""
    commands = sum(len(s.commands) for s in data.sessions)
    actions = sum(len(s.actions) for s in data.sessions)
    waits = sum(len(s.waits) for s in data.sessions)
    return (
        f"_Timeline: {commands} commands, {actions} actions, {waits} waits; "
        "`longpole export --perfetto PATH` shows them._\n"
    )


PLUGIN = CoreMarkdown()
"""The core.markdown plugin."""
