"""The ``clang`` section: headers ranked by the time the traces measured."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from longpole.analyze import analyze_run
from longpole.enriched import Enriched
from longpole.export import export_report
from longpole.jsonfields import load_dataclass
from longpole.model import PluginStatus
from longpole.paths import RootedPath
from longpole.plugins import core_markdown, core_terminal
from longpole.plugins.clang import (
    NO_HEADERS_HINT,
    NO_TRACES_HINT,
    NOT_ENRICHED_HINT,
    PLUGIN,
    SECTION_VERSION,
    ClangSection,
    HeaderCost,
)
from longpole.plugins.clang.trace import Phase
from longpole.report import REPORT_FILE, Report, read_report, write_report
from tests.support.clang import (
    HEAVY,
    LIGHT,
    attachment,
    enrich,
    pair,
    total,
    trace,
    two_traces,
)
from tests.support.schemas import report_errors


def _report(enriched: Enriched, *, top: int = 10) -> Report:
    report = analyze_run(enriched, [PLUGIN], top=top)
    (status,) = report.plugins
    assert status.status == "ok", status.message
    return report


def _section(enriched: Enriched, *, top: int = 10) -> ClangSection:
    section = _report(enriched, top=top).sections["clang"]
    assert section.version == SECTION_VERSION
    return load_dataclass(ClangSection, section.data)


def _both(tmp_path: Path) -> Enriched:
    return enrich(tmp_path, two_traces(), [attachment(1, "build:1"), attachment(2, "build:2")])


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
    """Equal times in two compiles give the same answer on every run."""
    traces = {1: trace(*pair(HEAVY, 0, 10)), 2: trace(*pair(HEAVY, 0, 10))}
    section = _section(
        enrich(tmp_path, traces, [attachment(2, "build:2"), attachment(1, "build:1")])
    )
    assert section.headers[0].worst == "compile:app:source:a.cpp"


def test_compiles_are_ranked_by_compiler_time_and_top_cuts_the_lists(tmp_path: Path) -> None:
    """``top`` cuts headers, compiles and phases alike."""
    enriched = _both(tmp_path)
    section = _section(enriched, top=1)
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
    section = _section(
        enrich(tmp_path, traces, [attachment(1, "build:1"), attachment(2, "build:2")])
    )
    assert section.phases == (
        Phase(name="ParseClass", us=100, count=5),
        Phase(name="Optimizer", us=20, count=1),
    )


def test_a_compile_without_a_trace_is_counted(tmp_path: Path) -> None:
    """The second compile has no attachment."""
    enriched = enrich(tmp_path, {1: two_traces()[1]}, [attachment(1, "build:1")])
    section = _section(enriched)
    assert (section.traced, section.untraced) == (1, 1)
    assert section.hints == ()


def test_no_traces_gives_the_flag_hint(tmp_path: Path) -> None:
    """Without any trace the section says how to get one."""
    section = _section(enrich(tmp_path, {}, []))
    assert (section.traced, section.untraced) == (0, 2)
    assert section.hints == (NO_TRACES_HINT,)
    assert (section.headers, section.compiles, section.phases) == ((), (), ())


def test_include_time_without_include_events_gives_the_granularity_hint(tmp_path: Path) -> None:
    """The compiler spent time in includes, but all were under the granularity."""
    enriched = enrich(tmp_path, {1: trace(total("Source", 300))}, [attachment(1, "build:1")])
    assert _section(enriched).hints == (NO_HEADERS_HINT,)


def test_traces_of_files_without_includes_give_no_granularity_hint(tmp_path: Path) -> None:
    """A trace with no include time at all (a C file, say) is not a granularity problem."""
    enriched = enrich(tmp_path, {1: trace()}, [attachment(1, "build:1")])
    assert _section(enriched).hints == ()


def _with_clang_record(enriched: Enriched, record: PluginStatus | None) -> Enriched:
    others = tuple(p for p in enriched.plugins if p.id != "clang")
    return replace(enriched, plugins=others if record is None else (*others, record))


def test_a_run_enriched_without_clang_says_to_select_it_there(tmp_path: Path) -> None:
    """No enrich record is not the same as no traces: a hint and a warning say what to do."""
    enriched = _with_clang_record(_both(tmp_path), None)
    report = analyze_run(enriched, [PLUGIN], top=10)
    (status,) = report.plugins
    assert status.status == "ok"
    assert any("did not run at enrich" in w for w in status.warnings)
    data = load_dataclass(ClangSection, report.sections["clang"].data)
    assert data.hints == (NOT_ENRICHED_HINT,)


def test_a_failed_enrich_leaves_no_section_and_names_the_failure(tmp_path: Path) -> None:
    """The section would claim no traces, which is wrong; the warning carries the reason."""
    failed = PluginStatus(id="clang", version="0", status="failed", elapsed_ms=1, message="boom")
    enriched = _with_clang_record(_both(tmp_path), failed)
    report = analyze_run(enriched, [PLUGIN], top=10)
    (status,) = report.plugins
    assert "clang" not in report.sections
    assert any("enrich failed: boom" in w for w in status.warnings)


def test_the_section_is_in_a_report_the_schema_and_a_reader_accept(tmp_path: Path) -> None:
    """A section of a plugin the schema does not know is plain data, and it survives a write."""
    report = _report(_both(tmp_path))
    write_report(tmp_path, report)
    assert report_errors(json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))) == []
    assert read_report(tmp_path).sections == report.sections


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
    attachments = [attachment(1, "build:1"), attachment(2, "build:2")]
    enriched = enrich(tmp_path, traces, attachments)
    full = _section(enriched, top=100).phases
    assert len(full) == 30
    assert {p.name: p.us for p in full}["P05"] == 105
    assert {p.name: p.us for p in full}["P15"] == 230
    assert [p.name for p in _section(enriched, top=3).phases] == ["P19", "P18", "P17"]
