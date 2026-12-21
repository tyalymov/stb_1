"""The ``clang`` section: headers ranked by the time the traces measured."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.export import export_report
from longpole.jsonfields import load_dataclass
from longpole.paths import RootedPath
from longpole.plugins import core_markdown, core_terminal
from longpole.plugins.clang import (
    HEADER_TYPE,
    ID,
    INCLUDES_EDGE,
    NO_HEADERS_HINT,
    NO_TRACES_HINT,
    PLUGIN,
    SECTION_VERSION,
    ClangSection,
    HeaderCost,
)
from longpole.plugins.clang.trace import Phase
from longpole.report import REPORT_FILE, Report, read_report, write_report
from longpole.run import Command
from tests.support.clang import (
    HEAVY,
    LIGHT,
    pair,
    total,
    trace,
    traced,
    two_traces,
    with_clang,
)
from tests.support.runs import Analysed, command, run_of
from tests.support.schemas import report_errors


def _report(result: Analysed) -> Report:
    (status,) = (s for s in result.report.plugins if s.id == "clang")
    assert status.status == "ok", status.message
    return result.report


def _section(result: Analysed) -> ClangSection:
    section = _report(result).sections["clang"]
    assert section.version == SECTION_VERSION
    return load_dataclass(ClangSection, section.data)


def _both(tmp_path: Path, *, top: int = 10) -> Analysed:
    return traced(tmp_path, two_traces(), top=top)


def test_headers_are_ranked_by_total_inclusive_time_with_the_worst_compile(
    tmp_path: Path,
) -> None:
    """Heavy is in two compiles (3000 + 2000 us); the worst is the one that spent more."""
    section = _section(_both(tmp_path))
    assert section.headers == (
        HeaderCost(
            path=RootedPath(root="source", path="include/heavy.hpp"),
            total_us=5000,
            self_us=5000,
            tus=2,
            max_us=3000,
            worst="compile:app:source:a.cpp",
        ),
        HeaderCost(
            path=RootedPath(root="source", path="include/light.hpp"),
            total_us=100,
            self_us=100,
            tus=1,
            max_us=100,
            worst="compile:app:source:a.cpp",
        ),
        HeaderCost(
            path=RootedPath(root="external", path="/sdk/usr/include/vector"),
            total_us=80,
            self_us=80,
            tus=1,
            max_us=80,
            worst="compile:app:source:a.cpp",
        ),
    )
    assert (section.traced, section.untraced, section.hints) == (2, 0, ())


def test_the_worst_compile_ties_go_to_the_smaller_action_id(tmp_path: Path) -> None:
    """Equal times in two compiles give the same answer whatever order the compiles have."""
    compiles: list[Command] = []
    for n, source in ((2, "b.cpp"), (1, "a.cpp")):
        file = tmp_path / f"trace{n}.json"
        file.write_text(trace(*pair(HEAVY, 0, 10)), encoding="utf-8")
        compiles.append(command(f"build:{n}", "compile", target="app", source=source, trace=file))
    section = _section(with_clang(run_of(*compiles)))
    assert section.headers[0].worst == "compile:app:source:a.cpp"


def test_compiles_are_ranked_by_compiler_time_and_top_cuts_the_lists(tmp_path: Path) -> None:
    """``top`` cuts headers, compiles and phases alike."""
    section = _section(_both(tmp_path, top=1))
    assert [c.action for c in section.compiles] == ["compile:app:source:a.cpp"]
    assert section.compiles[0].compiler_us == 5000
    assert section.compiles[0].source == RootedPath(root="source", path="a.cpp")
    assert [h.path.path for h in section.headers] == ["include/heavy.hpp"]


def test_phases_are_added_up_over_the_compiles(tmp_path: Path) -> None:
    """A phase in two compiles is one row with both times and counts."""
    traces = {
        1: trace(total("ParseClass", 70, 3), total("Optimizer", 20), *pair(LIGHT, 0, 5)),
        2: trace(total("ParseClass", 30, 2)),
    }
    section = _section(traced(tmp_path, traces))
    assert section.phases == (
        Phase(name="ParseClass", us=100, count=5),
        Phase(name="Optimizer", us=20, count=1),
    )


def test_a_compile_without_a_trace_is_counted(tmp_path: Path) -> None:
    """The second compile has no trace."""
    section = _section(traced(tmp_path, {1: two_traces()[1]}))
    assert (section.traced, section.untraced) == (1, 1)
    assert section.hints == ()


def test_no_traces_gives_the_flag_hint(tmp_path: Path) -> None:
    """Without any trace the section says how to get one."""
    section = _section(traced(tmp_path, {}))
    assert (section.traced, section.untraced) == (0, 2)
    assert section.hints == (NO_TRACES_HINT,)
    assert (section.headers, section.compiles, section.phases) == ((), (), ())


def test_include_time_without_include_events_gives_the_granularity_hint(tmp_path: Path) -> None:
    """The compiler spent time in includes, but all were under the granularity."""
    result = traced(tmp_path, {1: trace(total("Source", 300))})
    assert _section(result).hints == (NO_HEADERS_HINT,)


def test_traces_of_files_without_includes_give_no_granularity_hint(tmp_path: Path) -> None:
    """A trace with no include time at all (a C file, say) is not a granularity problem."""
    result = traced(tmp_path, {1: trace()})
    assert _section(result).hints == ()


def test_a_failure_after_the_graph_is_built_leaves_nothing_of_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its headers, include edges and ext go with the section; the report names the failure."""

    def boom(ctx: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(PLUGIN, "_write_section", boom)
    result = _both(tmp_path)
    assert "clang" not in result.report.sections
    assert [(s.status, s.message) for s in result.report.plugins if s.id == "clang"] == [
        ("failed", "RuntimeError: boom")
    ]
    assert [e for e in result.graph.nodes if e.node.type == HEADER_TYPE or ID in e.ext] == []
    assert [e for e in result.graph.edges if e.edge.type == INCLUDES_EDGE] == []


def test_the_section_is_in_a_report_the_schema_and_a_reader_accept(tmp_path: Path) -> None:
    """A section of a plugin the schema does not know is plain data, and it survives a write."""
    report = _report(_both(tmp_path))
    write_report(tmp_path / REPORT_FILE, report)
    assert report_errors(json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))) == []
    assert read_report(tmp_path / REPORT_FILE).sections == report.sections


def test_both_text_formats_show_the_section_as_a_generic_tree(tmp_path: Path) -> None:
    """Until the plugin draws it, the export shows the data as a tree with the header paths."""
    report = _report(_both(tmp_path))
    for format_ in ("terminal", "markdown"):
        text, _ = export_report(report, format_, [core_terminal.PLUGIN, core_markdown.PLUGIN])
        assert text is not None
        assert "clang" in text
        assert "include/heavy.hpp" in text


def test_phases_are_summed_over_all_names_and_cut_only_by_top(tmp_path: Path) -> None:
    """Two compiles with different phase sets: a phase outside each top 12 still adds up."""
    first = [total(f"P{n:02d}", 100 + n) for n in range(20)]
    second = [total(f"P{n:02d}", 100 + n) for n in range(10, 30)]
    traces = {1: trace(*first), 2: trace(*second)}
    full = _section(traced(tmp_path, traces, top=100)).phases
    assert len(full) == 30
    assert {p.name: p.us for p in full}["P05"] == 105
    assert {p.name: p.us for p in full}["P15"] == 230
    top3 = _section(traced(tmp_path, traces, top=3)).phases
    assert [p.name for p in top3] == ["P19", "P18", "P17"]
