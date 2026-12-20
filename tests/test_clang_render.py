"""The ``clang`` section drawn as a terminal table and as Markdown."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from longpole.analyze import analyze_run
from longpole.export import export_report
from longpole.plugins import core_actions
from longpole.plugins.clang import NO_TRACES_HINT, PLUGIN
from longpole.report import Report, Section
from tests.support.clang import attachment, enrich, pair, total, trace, two_traces
from tests.support.reports import header_of
from tests.support.runs import CMakeStandIn

PLUGINS = [CMakeStandIn(), core_actions.PLUGIN, PLUGIN]


def _report(tmp_path: Path, traces: dict[int, str] | None = None) -> Report:
    found = two_traces() if traces is None else traces
    enriched = enrich(
        tmp_path, found, [attachment(n, f"build:{n}") for n in sorted(found)], compiles=2
    )
    return analyze_run(
        enriched, [PLUGINS[0], PLUGINS[1], PLUGIN], top=10, header=header_of(enriched.run)
    )


def _export(report: Report, format_: str) -> tuple[str, tuple[str, ...], str]:
    text, statuses = export_report(report, format_, PLUGINS)
    (status,) = statuses
    assert text is not None
    return text, status.warnings, status.status


def test_the_terminal_gets_a_header_table_with_times_in_milliseconds(tmp_path: Path) -> None:
    """Sub-millisecond headers still show a decimal; paths are joined with the run's roots."""
    text, warnings, status = _export(_report(tmp_path), "terminal")
    assert (status, warnings) == ("ok", ())
    assert "most expensive headers" in text
    assert "/s/include/heavy.hpp" in text
    assert "5.0 ms" in text and "0.1 ms" in text
    assert "/s/a.cpp" in text  # the compiles table
    assert "overlap" in text


def test_markdown_has_the_header_table_and_folds_the_compiles(tmp_path: Path) -> None:
    """Headers are a table; compiles and phases are in collapsible blocks."""
    traces = {
        1: trace(*pair("/s/h.hpp", 0, 10), total("ParseClass", 700, 3)),
        2: trace(),
    }
    text, _, status = _export(_report(tmp_path, traces), "markdown")
    assert status == "ok"
    assert "### Clang compile traces" in text
    assert "| `/s/h.hpp` | 0.0 ms | 0.0 ms | 1 | 0.0 ms |" in text
    assert "<details><summary>Slowest compiles</summary>" in text
    assert "| `ParseClass` | 0.7 ms | 3 |" in text


def test_a_time_that_rounds_to_a_second_is_not_shown_as_a_thousand_milliseconds(
    tmp_path: Path,
) -> None:
    """999.96 ms is above the largest value the millisecond format can print."""
    traces = {1: trace(total("Slow", 999_960), total("Quick", 999_940)), 2: trace()}
    text, _, _ = _export(_report(tmp_path, traces), "markdown")
    assert "1000.0 ms" not in text
    assert "| `Quick` | 999.9 ms | 1 |" in text


def test_markdown_honours_the_row_budget(tmp_path: Path) -> None:
    """A tiny size limit lowers the rows until the folded blocks go and the table is cut."""
    report = _report(tmp_path)
    full, _, _ = _export(report, "markdown")
    small, _ = export_report(report, "markdown", PLUGINS, limit_bytes=len(full) - 1)
    assert small is not None
    assert len(small) < len(full)
    assert "<details>" not in small or "light.hpp" not in small


def test_a_cell_with_a_pipe_cannot_end_the_row(tmp_path: Path) -> None:
    """A header path with a pipe is escaped the way the core tables escape it."""
    report = _report(tmp_path, {1: trace(*pair("/s/a|b.hpp", 0, 10)), 2: trace()})
    text, _, _ = _export(report, "markdown")
    assert "`/s/a\\|b.hpp`" in text


def test_the_hints_are_drawn(tmp_path: Path) -> None:
    """With no traces the section is only a count and the hint, in both formats."""
    report = _report(tmp_path, {})
    for format_ in ("terminal", "markdown"):
        text, _, _ = _export(report, format_)
        assert NO_TRACES_HINT in " ".join(text.split())


def test_an_unknown_section_version_is_left_to_the_tree_with_a_warning(tmp_path: Path) -> None:
    """The plugin draws nothing, so the export falls back to the generic tree."""
    report = _report(tmp_path)
    section = report.sections["clang"]
    report = replace(report, sections={"clang": Section(version=2, data=section.data)})
    for format_ in ("terminal", "markdown"):
        text, warnings, _ = _export(report, format_)
        assert warnings and "version 2" in warnings[0]
        assert "total_us" in text


def test_data_that_does_not_fit_is_left_to_the_tree_with_a_warning(tmp_path: Path) -> None:
    """A version 1 section of the wrong shape is a warning, not a failure."""
    report = _report(tmp_path)
    report = replace(report, sections={"clang": Section(version=1, data={"traced": "many"})})
    text, warnings, status = _export(report, "terminal")
    assert status == "ok"
    assert "does not fit" in warnings[0]
    assert "traced" in text


def test_other_formats_are_left_alone(tmp_path: Path) -> None:
    """The plugin declares its formats, so it gets no status for the others."""
    _, statuses = export_report(_report(tmp_path), "perfetto", PLUGINS)
    assert statuses == ()
