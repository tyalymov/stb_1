"""``core.summary`` adds up a run the way a person would read it."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from longpole.jsonfields import load_dataclass
from longpole.paths import RootedPath
from longpole.plugins import core_summary
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Run
from tests.support.reports import analyzed, failing, sample_run, validate_report, without_session
from tests.support.runs import listed_test
from tests.support.schemas import report_errors


def _data(run: Run, *, top: int = 10) -> core_summary.SummaryData:
    report = analyzed(run, core_summary.PLUGIN, top=top)
    status = next(s for s in report.plugins if s.id == "core.summary")
    assert status.status == "ok", status.message
    return _read(report)


def _read(report: Report) -> core_summary.SummaryData:
    section = report.sections["core.summary"]
    assert section.version == core_summary.SECTION_VERSION
    return load_dataclass(core_summary.SummaryData, section.data)


def test_each_session_separates_span_from_busy_time() -> None:
    """Span is wall clock over every command; busy time adds up only the leaf commands."""
    sessions = {s.kind: s for s in _data(sample_run()).sessions}
    assert list(sessions) == ["configure", "build", "test"]
    build = sessions["build"]
    assert build.span_ms == 1506
    assert build.busy_ms == 30 + 3 * 24 + 3 * 36
    assert build.command_count == 8
    assert build.failed_count == 0
    assert (build.cmake_version, build.generator) == ("4.4.4", "Ninja")
    assert build.started_at == "2023-11-14T22:13:20.900000+00:00"
    assert (sessions["test"].busy_ms, sessions["test"].command_count) == (50, 2)


def test_phases_follow_the_display_order_and_skip_wrappers() -> None:
    """Configure before custom before compile before link; the wrappers are no phase."""
    phases = _data(sample_run()).phases
    assert [(p.role, p.count, p.total_ms) for p in phases] == [
        ("configure", 1, 272),
        ("custom", 1, 30),
        ("compile", 3, 72),
        ("link", 3, 108),
        ("test", 1, 50),
    ]


def test_targets_add_up_every_command_of_their_actions() -> None:
    """A target's total is its compiles plus its links, with the mix spelled out."""
    targets = _data(sample_run()).slowest_targets
    assert [(t.name, t.total_ms, t.count, t.detail, t.path) for t in targets] == [
        ("a", 60, 2, "1 compile, 1 link", None),
        ("b", 60, 2, "1 compile, 1 link", None),
        ("c", 60, 2, "1 compile, 1 link", None),
    ]


def test_a_test_does_not_count_towards_its_target() -> None:
    """Tests are timed by core.tests; a test that runs a target's program adds nothing here."""
    run = sample_run()
    run = replace(
        run,
        targets=replace(
            run.targets,
            nodes=tuple(
                replace(n, artifacts=(RootedPath(root="build", path="t1"),)) if n.name == "c" else n
                for n in run.targets.nodes
            ),
        ),
        tests=(listed_test("t1", "t1", line=12),),
    )
    by_name = {t.name: t for t in _data(run).slowest_targets}
    assert (by_name["c"].total_ms, by_name["c"].detail) == (60, "1 compile, 1 link")


def test_sources_are_ranked_by_compile_time_and_carry_their_path() -> None:
    """Translation units are named by their source path and carry the language."""
    sources = _data(sample_run(), top=2).slowest_sources
    assert [e.name for e in sources] == ["gen_a.c", "gen_b.c"]
    assert [e.path for e in sources] == [
        RootedPath(root="source", path="gen_a.c"),
        RootedPath(root="source", path="gen_b.c"),
    ]
    assert all(e.total_ms == 24 and e.count == 1 and e.detail == "C" for e in sources)


def test_a_source_compiled_for_two_targets_is_one_row() -> None:
    """Rows are by source, so what two targets spend on one file is added."""
    run = sample_run()
    twin = replace(
        next(c for c in run.commands if c.id == "build:2"),
        id="build:20",
        target="b",
        start_ms=run.commands[-1].start_ms + 1,
    )
    run = replace(run, commands=(*run.commands, twin))
    first = _data(run).slowest_sources[0]
    assert (first.name, first.total_ms, first.count) == ("gen_a.c", 48, 2)


def test_custom_commands_are_named_by_their_outputs_and_say_how_they_ended() -> None:
    """A custom command that failed carries its exit code."""
    run = failing(sample_run(), "build:1", 3)
    custom = _data(run).slowest_custom
    assert [(e.name, e.total_ms, e.detail) for e in custom] == [("gen_a.c", 30, "failed (exit 3)")]
    assert _data(sample_run()).slowest_custom[0].detail == "passed"
    assert _data(run).sessions[1].failed_count == 1


def test_a_failing_test_counts_once_not_with_its_wrapper() -> None:
    """The ctest wrapper fails with its test; only the test is a failed command."""
    run = failing(failing(sample_run(), "test:2", 1), "test:1", 8)
    test = _data(run).sessions[2]
    assert (test.command_count, test.failed_count) == (2, 1)


def test_the_tables_hold_at_most_top_rows() -> None:
    """``top`` limits every slowest table."""
    data = _data(sample_run(), top=1)
    assert len(data.slowest_sources) == len(data.slowest_targets) == len(data.slowest_custom) == 1


def test_a_full_run_has_no_hints_and_carries_the_run_ext() -> None:
    """Nothing is missing, so nothing is said; assemble plugins' output rides along."""
    run = replace(sample_run(), ext={"acme.sccache": {"hits": 12}})
    data = _data(run)
    assert data.hints == ()
    assert data.ext == {"acme.sccache": {"hits": 12}}


def test_an_empty_run_gives_zeros_and_the_no_build_hint() -> None:
    """A store without a build still gets a summary, which says what to check."""
    data = _data(
        replace(
            sample_run(),
            sessions=(),
            commands=(),
            targets=replace(sample_run().targets, nodes=(), edges=()),
        )
    )
    assert (data.sessions, data.phases, data.slowest_targets) == ((), (), ())
    assert data.hints == (core_summary.NO_BUILD_HINT,)
    for cause in ("PATH", "configured before `longpole enable`", "--store"):
        assert cause in core_summary.NO_BUILD_HINT


def test_a_build_without_configure_gets_the_configure_hint() -> None:
    """The configure of the build's key was not stored; the hint asks for another one."""
    data = _data(without_session(sample_run(), "configure"))
    assert data.hints == (core_summary.NO_CONFIGURE_HINT,)
    assert [s.kind for s in data.sessions] == ["build", "test"]


def test_a_configure_alone_gets_no_hint() -> None:
    """A configure is the setup the hint asks for."""
    run = without_session(without_session(sample_run(), "build"), "test")
    assert _data(run).hints == ()


def test_a_test_only_run_gets_the_configure_hint() -> None:
    """The critical path of such a run points at the hints, so they must say something."""
    run = without_session(without_session(sample_run(), "build"), "configure")
    assert _data(run).hints == (core_summary.NO_CONFIGURE_HINT,)


def test_the_section_obeys_the_report_schema(tmp_path: Path) -> None:
    """What the plugin writes is what the published schema describes."""
    write_report(tmp_path / REPORT_FILE, analyzed(sample_run(), core_summary.PLUGIN))
    validate_report(tmp_path / REPORT_FILE)


def test_a_section_that_breaks_the_schema_is_caught(tmp_path: Path) -> None:
    """The schema is strict about the summary, so a drifting writer fails the test."""
    report = analyzed(sample_run(), core_summary.PLUGIN)
    write_report(tmp_path / REPORT_FILE, report)
    document = json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))
    document["sections"]["core.summary"]["data"]["surprise"] = 1
    assert report_errors(document)
    document["sections"]["core.summary"]["data"].pop("surprise")
    document["sections"]["core.summary"]["version"] = 2
    assert report_errors(document)
