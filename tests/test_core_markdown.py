"""What the Markdown snapshot of the core sections shows, on the sample run."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from longpole.cli import main
from longpole.export import DEFAULT_LIMIT, export_report
from longpole.model import PluginStatus
from longpole.plugins import core_markdown
from longpole.report import Report, Section
from longpole.store import Store
from tests.support.cmake import CMakeProject
from tests.support.reports import report_of, sample_run
from tests.support.text import normalize


def _markdown(
    report: Report, *, limit: int = DEFAULT_LIMIT
) -> tuple[str, tuple[PluginStatus, ...]]:
    text, statuses = export_report(report, "markdown", [core_markdown.PLUGIN], limit_bytes=limit)
    assert text is not None
    return text, statuses


def _sample() -> str:
    text, statuses = _markdown(report_of(sample_run()))
    assert [s.status for s in statuses] == ["ok"]
    return text


def _edited(report: Report, section: str, edit: Callable[[dict[str, Any]], object]) -> Report:
    """The report with one section's data changed by ``edit``, which gets a copy."""
    sections = dict(report.sections)
    data = copy.deepcopy(sections[section].data)
    edit(cast("dict[str, Any]", data))
    sections[section] = Section(version=sections[section].version, data=data)
    return replace(report, sections=sections)


def test_snapshot_has_headline_sections_and_the_gantt_chart() -> None:
    """The headline carries the key numbers; every section is present; the chain is drawn."""
    text = _sample()
    flat = normalize(text)
    assert flat.startswith("## longpole: build `2026-12-17_10-15-00.123` `/b`")
    assert "**1.8 s** in sessions · 532 ms busy · 11 commands · critical path" in flat
    assert "critical path 132 ms (9% of the build span)" in flat
    for heading in ("### Critical path", "### Parallelism", "### Artifacts", "### Tests"):
        assert heading in flat
    assert "gen_a.c custom (24 ms)" not in flat, "a custom command is labelled with its target"
    assert "| target | kind | time | what | waited because |" in flat
    assert "CMakeLists.txt:40 target_link_libraries" in flat
    assert "<details><summary>Slowest targets</summary>" in flat
    assert "| phase | commands | total | share |" in flat
    # Line structure is the contract here: Mermaid reads the chart line by line,
    # and the snapshot is appended to a job summary, so it ends in one newline.
    assert "```mermaid\ngantt\n    dateFormat x\n" in text
    assert "\n    a compile (24 ms) :t" in text
    assert "\n    c link (36 ms) :t" in text
    assert "\n    t1 test (50 ms) :t0" in text, "a test is labelled with its name, not its program"
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_chain_bars_follow_each_other_on_the_model_clock() -> None:
    """Every bar starts where the one before ends, from zero."""
    # The Mermaid task lines are read as data, so their line format is compared as written.
    first_chart = _sample().split("```mermaid")[1].split("```")[0]
    bars = [
        line.rsplit(", ", 2)[1:]
        for line in first_chart.splitlines()
        if line.startswith("    ") and " :t" in line
    ]
    assert bars[0][0] == "0"
    assert [b[1] for b in bars[:-1]] == [b[0] for b in bars[1:]]


def _no_chain(data: dict[str, Any]) -> None:
    data["chains"] = []
    data["unavailable"] = "no action ran in this run, so there is no chain"


def _odd_path(data: dict[str, Any]) -> None:
    data["slowest_sources"][0]["path"]["path"] = "a|b.c"


def test_without_a_chain_the_section_states_the_reason() -> None:
    """An unavailable path means no chart; the section is one sentence."""
    report = _edited(
        report_of(sample_run()),
        "core.critical_path",
        _no_chain,
    )
    text, _ = _markdown(report)
    flat = normalize(text)
    assert "gantt" not in flat
    assert "### Critical path No action ran in this run, so there is no chain." in flat
    # The headline is one line of its own; only that line must skip the path.
    headline = next(line for line in text.splitlines() if " in sessions" in line)
    assert "critical path" not in headline, "the headline skips a missing path"


def test_pipes_in_names_do_not_break_tables() -> None:
    """A pipe in a path is escaped so the row keeps its cells."""
    report = _edited(
        report_of(sample_run()),
        "core.summary",
        _odd_path,
    )
    text, _ = _markdown(report)
    assert "a\\|b.c" in normalize(text)


def test_a_multi_line_cell_stays_one_row_and_a_long_one_is_cut() -> None:
    """Newlines collapse, backticks cannot close a code span, a long cell ends in an ellipsis."""

    def odd(data: dict[str, Any]) -> None:
        data["slowest_sources"][0]["path"]["path"] = "cc -c \\\n   `x` -o a.o\n" + "y" * 300

    text, _ = _markdown(_edited(report_of(sample_run()), "core.summary", odd))
    # The test is that newlines in a cell do not split the row, so lines are compared as written.
    row = next(line for line in text.splitlines() if "cc -c" in line)
    assert row.startswith("| `/s/cc -c \\ 'x' -o a.o yyy")
    assert "\u2026`" in row
    assert len(row) < 400
    assert "a.o\n" not in text


def test_the_snapshot_shrinks_to_fit_the_limit() -> None:
    """A long table under a small limit loses rows and says so."""

    def many(d: dict[str, Any]) -> None:
        d["slowest_sources"] = [
            {
                **d["slowest_sources"][0],
                "name": f"f{i}.c",
                "path": {"root": "source", "path": f"d{i}/f{i}.c"},
            }
            for i in range(300)
        ]

    report = _edited(report_of(sample_run()), "core.summary", many)
    full, _ = _markdown(report)
    small, _ = _markdown(report, limit=6_000)
    assert len(full.encode()) > len(small.encode())
    assert len(small.encode()) <= 6_000
    assert "Tables shortened" in normalize(small)
    assert "Tables shortened" not in normalize(full)


def test_a_report_without_a_build_says_so_in_the_title() -> None:
    """The empty store's report has no build to name."""
    report = report_of(sample_run())
    header = replace(report.header, build=None, key=None, tree=None)
    text, _ = _markdown(replace(report, header=header))
    assert normalize(text).startswith("## longpole: no build recorded")


def test_other_formats_are_left_alone() -> None:
    """The plugin does not run for the terminal, so it has no status there."""
    text, statuses = export_report(report_of(sample_run()), "terminal", [core_markdown.PLUGIN])
    assert text is not None and "```mermaid" not in normalize(text)
    assert statuses == ()


def test_a_section_of_an_unknown_version_or_shape_is_left_to_the_tree() -> None:
    """The plugin warns about data that does not fit, and the export draws a tree."""
    report = report_of(sample_run())
    sections = dict(report.sections)
    sections["core.sizes"] = Section(version=9, data={"total_bytes": 1})
    sections["core.utilization"] = Section(version=1, data={"sessions": "many"})
    text, statuses = _markdown(replace(report, sections=sections))
    flat = normalize(text)
    assert "<details><summary>core.sizes</summary>" in flat
    assert "<details><summary>core.utilization</summary>" in flat
    assert "### Critical path" in flat
    assert statuses[0].status == "ok"


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_snapshot_draws_the_chain(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real build gets a Gantt chart with the generators, the compiles and the links."""
    store = tmp_path / "store"
    assert main(["enable", str(chain.build_dir), "--store", str(store)]) == 0
    chain.configure()
    chain.build()
    assert main(["analyze", "--store", str(store)]) == 0
    capsys.readouterr()
    text, statuses = _markdown(Store(store).read_report("latest"))
    assert [s.status for s in statuses] == ["ok"]
    flat = normalize(text)
    assert "gantt" in flat
    for label in ("a compile (", "a custom (", "b link (", "c link ("):
        assert label in flat
    assert "CMakeLists.txt:50" in flat
    assert "lower bound" in flat
