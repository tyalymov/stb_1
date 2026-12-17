"""The ``core.markdown`` plugin: the core report sections as a Markdown snapshot.

GitHub renders a job summary and a check run's text as Markdown with tables,
collapsible ``<details>`` blocks and Mermaid diagrams. A job summary is capped
at about a megabyte, which the export stage's default budget fits; a check
run's text is capped at 65,535 characters and needs a smaller budget. The
snapshot leads with the numbers that decide whether to look further, draws each
critical path as a Gantt chart, and folds the long tables away. ``ctx.rows``
limits the rows of every table; when it is 0 the folded
blocks are left out. The export stage lowers it until the whole document fits.

A section this plugin does not know the version of, or whose data does not fit
the section's shape, is left to the generic tree, and the plugin says so in a
warning. It requires nothing: an analyzer that failed has no section, and the
rest still draws.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TypeVar

from longpole import __version__, units
from longpole.jsonfields import FieldError, load_dataclass
from longpole.paths import RootedPath
from longpole.plugins import (
    core_critical_path,
    core_sizes,
    core_summary,
    core_tests,
    core_timeline,
    core_utilization,
)
from longpole.plugins.api import PLUGIN_API_VERSION, ExportContext
from longpole.run import RunHeader

ID = "core.markdown"

_T = TypeVar("_T")


class CoreMarkdown:
    """Plugin that draws the core sections for the ``markdown`` format.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
        formats: The formats this plugin draws.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ()
    formats: tuple[str, ...] = ("markdown",)

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Draw every core section this plugin understands; do nothing for other formats."""
        if ctx.format != "markdown":
            return ()
        rows = ctx.rows
        run = ctx.report.run
        path = _load(ctx, core_critical_path.ID, core_critical_path.SECTION_VERSION, _PATH)
        warnings = (
            _draw(
                ctx,
                core_summary.ID,
                core_summary.SECTION_VERSION,
                core_summary.SummaryData,
                lambda data: _summary(run, data, path, rows),
            ),
            _draw(
                ctx,
                core_critical_path.ID,
                core_critical_path.SECTION_VERSION,
                _PATH,
                lambda data: _critical_path(run, data, rows),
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
                lambda data: _sizes(run, data, rows),
            ),
            _draw(
                ctx,
                core_tests.ID,
                core_tests.SECTION_VERSION,
                core_tests.TestsData,
                lambda data: _tests(run, data, rows),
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


def _shown(run: RunHeader, path: RootedPath | None, fallback: str) -> str:
    """A path in full, or ``fallback`` for a row that is not one file."""
    return run.absolute(path) if path is not None else fallback


def _summary(
    run: RunHeader,
    data: core_summary.SummaryData,
    path: core_critical_path.CriticalPathData | None,
    rows: int | None,
) -> str:
    """The title, the headline, the phases, then the slowest items folded away."""
    lines = [f"## longpole: run `{run.id}`", ""]
    if run.build_dir:
        lines.extend([f"`{run.build_dir}`", ""])
    lines.extend([_headline(data, path), ""])
    for hint in data.hints:
        lines.extend([f"> {hint}", ""])
    if data.sessions:
        lines.extend(
            _table(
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
            _table(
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
                lines.extend(_entries(run, title, entries[:rows]))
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


def _entries(run: RunHeader, title: str, entries: Sequence[core_summary.Entry]) -> list[str]:
    """A ranked table inside a collapsible block."""
    rows = [
        (
            f"`{_shown(run, e.path, e.name)}`",
            units.duration(e.total_ms),
            str(e.count),
            e.detail,
        )
        for e in entries
    ]
    return _folded(title, _table(("name", "time", "commands", "detail"), rows))


def _critical_path(
    run: RunHeader, data: core_critical_path.CriticalPathData, rows: int | None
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
                *_table(
                    ("target", "kind", "time", "what", "waited because"),
                    [
                        (
                            f"`{link.target}`" if link.target else "",
                            link.kind,
                            units.duration(link.weight_ms),
                            f"`{_shown(run, link.path, link.name)}`",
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
            _folded(
                "Custom commands outside any target",
                _table(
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


def _sizes(run: RunHeader, data: core_sizes.SizesData, rows: int | None) -> str:
    """Artifact sizes by kind, with the largest files folded away."""
    lines = ["### Artifacts", ""]
    if not data.by_kind:
        return "\n".join([*lines, "No artifact sizes were recorded.", ""])
    count = sum(total.count for total in data.by_kind)
    lines.extend([f"{units.size(data.total_bytes)} in {count} files.", ""])
    lines.extend(
        _table(
            ("kind", "files", "size"),
            [(t.kind, str(t.count), units.size(t.total_bytes)) for t in data.by_kind],
        )
    )
    lines.append("")
    if data.largest and rows != 0:
        lines.extend(
            _folded(
                "Largest artifacts",
                _table(
                    ("path", "size", "kind", "target"),
                    [
                        (
                            f"`{run.absolute(a.path)}`",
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


def _tests(run: RunHeader, data: core_tests.TestsData, rows: int | None) -> str:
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
                lines.extend(_folded(title, _results(run, results[:rows])))
        if data.not_run:
            lines.extend(
                [f"Listed but not run: {', '.join(f'`{name}`' for name in data.not_run)}.", ""]
            )
    return "\n".join(lines)


def _results(run: RunHeader, results: Sequence[core_tests.TestResult]) -> list[str]:
    """A table of tests with where each was defined."""
    return _table(
        ("name", "time", "runs", "result", "target", "defined at"),
        [
            (
                f"`{r.name}`",
                units.duration(r.total_ms),
                str(r.runs),
                "passed" if r.passed else ("failed" if r.passed is False else "unknown"),
                f"`{r.target}`" if r.target else "",
                f"`{run.absolute(r.defined_at.file)}:{r.defined_at.line}`"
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


def _folded(title: str, body: list[str]) -> list[str]:
    """A table inside a collapsible block."""
    return [f"<details><summary>{title}</summary>", "", *body, "", "</details>", ""]


_CELL_LIMIT = 200
"""Longest cell, in characters, before it is cut with an ellipsis."""


def _table(columns: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    """A GitHub-flavoured Markdown table.

    A cell stays on one line, so a command line with newlines cannot end the row.
    """
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for row in rows:
        lines.append("| " + " | ".join(_cell(cell) for cell in row) + " |")
    return lines


def _cell(text: str) -> str:
    """One cell: whitespace collapsed to single spaces, cut when long, pipes and backticks safe.

    A cell that is a code span (starts and ends with a backtick) keeps its two
    backticks; the ones inside become apostrophes, as a span cannot hold them.
    """
    text = " ".join(text.split())
    code = len(text) > 1 and text.startswith("`") and text.endswith("`")
    body = text[1:-1] if code else text
    if len(body) > _CELL_LIMIT:
        body = body[: _CELL_LIMIT - 1] + "\u2026"
    body = body.replace("|", "\\|")
    body = body.replace("`", "'") if code else body.replace("`", "\\`")
    return f"`{body}`" if code else body


PLUGIN = CoreMarkdown()
"""The core.markdown plugin."""
