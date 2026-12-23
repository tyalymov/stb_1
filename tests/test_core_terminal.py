"""What the terminal rendering of the core sections shows, on the sample run."""

from __future__ import annotations

from dataclasses import replace

from longpole.core.analysis import critical_path as core_critical_path
from longpole.core.analysis import sizes as core_sizes
from longpole.core.analysis import summary as core_summary
from longpole.core.analysis import timeline as core_timeline
from longpole.core.analysis import utilization as core_utilization
from longpole.export import export_report
from longpole.model import PluginStatus
from longpole.plugins import core_terminal
from longpole.plugins.api import Plugin
from longpole.report import Report, Section
from tests.support.reports import report_of, sample_run, without_session

ANALYZERS: tuple[Plugin, ...] = (
    core_summary.PLUGIN,
    core_critical_path.PLUGIN,
    core_utilization.PLUGIN,
    core_sizes.PLUGIN,
    core_timeline.PLUGIN,
)


def _terminal(report: Report) -> tuple[str, tuple[PluginStatus, ...]]:
    text, statuses = export_report(report, "terminal", [core_terminal.PLUGIN])
    assert text is not None
    return text, statuses


def _sample() -> str:
    text, statuses = _terminal(report_of(sample_run(), *ANALYZERS))
    assert [s.status for s in statuses] == ["ok"]
    return text


def test_the_summary_opens_with_the_build_and_its_sessions() -> None:
    """The build, its key, the roots, then one row per session."""
    text = _sample()
    assert text.startswith(
        "build 2026-12-17_10-15-00.123\nkey: 2026-12-17_10-14-00.0000_a1b2c3\n"
        "build dir: /b\nsource dir: /s\n\n"
    )
    assert "configure │ 272 ms │ 272 ms │        1 │      0" in text
    assert "build     │  1.5 s │ 210 ms │        8 │      0" in text


def test_a_report_without_a_build_says_so_where_the_build_would_be() -> None:
    """The empty store's report has no build, key or roots to name."""
    report = report_of(sample_run(), *ANALYZERS)
    header = replace(report.header, build=None, key=None, tree=None, source_dir=None)
    text, _ = _terminal(replace(report, header=header))
    assert text.startswith("no build recorded\n\n")


def test_slowest_sources_show_full_paths_with_the_shared_directory_in_the_caption() -> None:
    """The directory moves to the caption, so the rows stay short."""
    text = _sample()
    assert "slowest sources (under /s)" in text
    assert "gen_a.c │ 24 ms │        1 │ C" in text


def test_the_critical_path_row_gives_the_reason_and_the_cmake_line() -> None:
    """A link that waited says why, and where the dependency was declared."""
    text = _sample()
    assert "critical path, build: 132 ms lower bound, 9% of the 1.5 s span" in text
    assert "b links a (CMakeLists.txt:40 target_link_libraries)" in text
    assert "c links b (CMakeLists.txt:41 target_link_libraries)" in text
    assert "link liba.dylib reads CMakeFiles/a.dir/gen_a.c.o" in text


def test_each_session_gets_its_own_chain_and_parallelism() -> None:
    """The test session has a chain of one, and both sessions have utilization."""
    text = _sample()
    assert "critical path, test: 50 ms lower bound, 83% of the 60 ms span" in text
    assert "parallelism, build: peak 1 of 8 cores, average 1.0" in text
    assert "parallelism, test: peak 1 of 8 cores, average 1.0" in text


def test_sizes_and_the_timeline_line() -> None:
    """Sizes strip the build directory; the timeline is one line."""
    text = _sample()
    assert "artifacts: 700 B in 7 files" in text
    assert "largest artifacts (under /b)" in text
    assert "libc.dylib" in text
    assert "timeline: 11 commands, 8 actions, 6 waits;" in text


def test_the_tests_section_says_where_a_test_was_defined() -> None:
    """core.tests is a built-in plugin, so its section is in every report."""
    text = _sample()
    assert "tests: 1 ran, 50 ms in total" in text
    assert "/s/CMakeLists.txt:12" in text


def test_sections_come_in_display_order() -> None:
    """Summary first, then the path, parallelism, sizes and the timeline."""
    text = _sample()
    marks = ["build 2026", "critical path, build", "parallelism, build", "artifacts:", "timeline:"]
    positions = [text.index(mark) for mark in marks]
    assert positions == sorted(positions)


def test_the_no_configure_hint_is_shown() -> None:
    """A build without a configure says what to do about it."""
    text, _ = _terminal(report_of(without_session(sample_run(), "configure"), *ANALYZERS))
    assert "hint: This build has no configure" in text


def test_a_section_of_another_version_falls_back_to_the_tree() -> None:
    """The plugin draws only the versions it knows."""
    report = report_of(sample_run(), *ANALYZERS)
    sections = dict(report.sections)
    sections["core.sizes"] = Section(version=9, data={"total_bytes": 1})
    text, statuses = _terminal(replace(report, sections=sections))
    assert "core.sizes\n  total_bytes: 1" in text
    assert statuses[0].status == "ok"


def test_data_that_does_not_fit_is_a_warning_and_a_tree_not_a_failure() -> None:
    """One malformed section does not take the others down."""
    report = report_of(sample_run(), *ANALYZERS)
    sections = dict(report.sections)
    sections["core.sizes"] = Section(version=1, data={"total_bytes": "many"})
    text, statuses = _terminal(replace(report, sections=sections))
    assert "core.sizes\n  total_bytes: many" in text
    assert "parallelism, build" in text
    assert statuses[0].status == "ok"
    assert "core.sizes: not drawn as a table" in statuses[0].warnings[0]


def test_other_formats_are_left_alone() -> None:
    """The plugin does not run for markdown, so it has no status there."""
    text, statuses = export_report(
        report_of(sample_run(), *ANALYZERS), "markdown", [core_terminal.PLUGIN]
    )
    assert text is not None and "parallelism, build" not in text
    assert statuses == ()
