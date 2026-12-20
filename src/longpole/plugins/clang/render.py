"""The ``clang`` section as a terminal table and as Markdown.

Imported by the export hook only, so that a run without an export does not
load ``rich``. Times are shown in milliseconds with one decimal below a
second, because most headers cost far less than that.
"""

from __future__ import annotations

from rich.console import RenderableType
from rich.text import Text

from longpole import units
from longpole.markdown import folded
from longpole.markdown import table as markdown_table
from longpole.model import BuildHeader
from longpole.paths import RootedPath
from longpole.plugins.clang import ClangSection
from longpole.tables import render, strip_common_dir, table

_OVERLAP_NOTE = (
    "Inclusive times of different headers overlap, because a header holds the time of the "
    "headers it includes; do not add that column up. Self time adds up."
)


def _time(us: int | None) -> str:
    """Microseconds as milliseconds with a decimal, or whole seconds and minutes when long."""
    if us is None:
        return "-"
    if us < 999_950:  # 999.96 ms would print as 1000.0 ms
        return f"{us / 1000:.1f} ms"
    return units.duration(us // 1000)


def _shown(header: BuildHeader, path: RootedPath) -> str:
    return header.absolute(path)


def _summary(data: ClangSection) -> str:
    return f"{data.traced} compiles traced, {data.untraced} without a trace."


def _phases_line(data: ClangSection) -> str:
    return "phases: " + ", ".join(f"{p.name} {_time(p.us)}" for p in data.phases)


def terminal(header: BuildHeader, data: ClangSection) -> str:
    """Header and compile tables, a line of phases and the hints, as plain text."""
    parts: list[RenderableType] = [Text(f"clang: {_summary(data)}")]
    if data.headers:
        prefix, names = strip_common_dir([_shown(header, h.path) for h in data.headers])
        caption = "most expensive headers" + (f" (under {prefix})" if prefix else "")
        parts.append(
            table(
                caption,
                ("header", "total", "self", "compiles", "max"),
                [
                    (name, _time(h.total_us), _time(h.self_us), str(h.tus), _time(h.max_us))
                    for name, h in zip(names, data.headers, strict=True)
                ],
                right_aligned=(1, 2, 3, 4),
            )
        )
        parts.append(Text(_OVERLAP_NOTE))
    if data.compiles:
        parts.append(
            table(
                "slowest compiles",
                ("compile", "total", "frontend", "backend", "includes"),
                [
                    (
                        _shown(header, c.source) if c.source else c.action,
                        _time(c.compiler_us),
                        _time(c.frontend_us),
                        _time(c.backend_us),
                        _time(c.headers_us),
                    )
                    for c in data.compiles
                ],
                right_aligned=(1, 2, 3, 4),
            )
        )
    if data.phases:
        parts.append(Text(_phases_line(data)))
    parts.extend(Text(f"hint: {hint}") for hint in data.hints)
    return render(*(item for part in parts for item in (part, Text(""))))


def markdown(header: BuildHeader, data: ClangSection, rows: int | None) -> str:
    """The headers as a table, the compiles and phases folded away; ``rows`` limits them."""
    lines = ["### Clang compile traces", "", _summary(data), ""]
    if data.headers and rows != 0:
        lines.extend(
            markdown_table(
                ("header", "total", "self", "compiles", "max"),
                [
                    (
                        f"`{_shown(header, h.path)}`",
                        _time(h.total_us),
                        _time(h.self_us),
                        str(h.tus),
                        _time(h.max_us),
                    )
                    for h in data.headers[:rows]
                ],
            )
        )
        lines.extend(["", f"_{_OVERLAP_NOTE}_", ""])
    if rows != 0:
        if data.compiles:
            lines.extend(
                folded(
                    "Slowest compiles",
                    markdown_table(
                        ("compile", "total", "frontend", "backend", "includes"),
                        [
                            (
                                f"`{_shown(header, c.source) if c.source else c.action}`",
                                _time(c.compiler_us),
                                _time(c.frontend_us),
                                _time(c.backend_us),
                                _time(c.headers_us),
                            )
                            for c in data.compiles[:rows]
                        ],
                    ),
                )
            )
        if data.phases:
            lines.extend(
                folded(
                    "Phases",
                    markdown_table(
                        ("phase", "total", "count"),
                        [(f"`{p.name}`", _time(p.us), str(p.count)) for p in data.phases[:rows]],
                    ),
                )
            )
    for hint in data.hints:
        lines.extend([f"_Hint: {hint}_", ""])
    return "\n".join(lines)
