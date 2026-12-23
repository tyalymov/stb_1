"""``core.tests`` writes a section of how the tests went."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from longpole.core.analysis import tests as ct
from longpole.jsonfields import load_dataclass
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Run
from tests.support.reports import EPOCH_MS, failing, report_of, sample_run, session, validate_report
from tests.support.runs import command, listed_test, run_of, target


def _read(report: Report) -> ct.TestsData:
    section = report.sections["core.tests"]
    assert section.version == ct.SECTION_VERSION
    return load_dataclass(ct.TestsData, section.data)


def _data(run: Run, *, top: int = 10) -> ct.TestsData:
    report = report_of(run, top=top)
    status = next(s for s in report.plugins if s.id == "core.tests")
    assert status.status == "ok", status.message
    return _read(report)


def _tests(*runs: tuple[str, int, int, int]) -> Run:
    """A test session with one command per ``(name, start, duration, exit)``."""
    commands = [
        command(
            f"test:{i}",
            "test",
            session="test",
            start=EPOCH_MS + s,
            duration=d,
            test_name=n,
            result=r,
        )
        for i, (n, s, d, r) in enumerate(runs, start=1)
    ]
    run = run_of(
        *commands, targets=[target("a::@1", "a")], tests=[listed_test(n) for n, *_ in runs]
    )
    return replace(run, sessions=(session("test", 0, 1000),))


def test_the_sample_test_has_its_definition_line_and_no_target() -> None:
    """The ``add_test`` frame of the listing rides on the result."""
    data = _data(sample_run())
    [result] = data.slowest
    assert (result.name, result.runs, result.total_ms, result.passed, result.result) == (
        "t1",
        1,
        50,
        True,
        0,
    )
    assert result.defined_at is not None
    assert (result.defined_at.file.path, result.defined_at.line) == ("CMakeLists.txt", 12)
    assert result.target is None
    assert (data.count, data.failed, data.total_ms, data.failures, data.not_run) == (
        1,
        0,
        50,
        (),
        (),
    )


def test_a_test_running_a_built_program_names_its_target() -> None:
    """The matched ``belongs_to`` edge gives the target name."""
    run = sample_run()
    run = replace(run, tests=(listed_test("t1", "libc.dylib", line=12),))
    assert _data(run).slowest[0].target == "c"


def test_failures_are_listed_and_counted() -> None:
    """A test whose last run exits non-zero is a failure, slowest first."""
    run = failing(sample_run(), "test:2", 3)
    data = _data(run)
    assert (data.count, data.failed) == (1, 1)
    assert [(f.name, f.passed, f.result) for f in data.failures] == [("t1", False, 3)]


def test_slowest_comes_first_and_top_caps_the_tables() -> None:
    """Tests rank by total time; ``--top`` caps the lists but not the counts."""
    run = _tests(("a", 0, 10, 0), ("b", 20, 30, 1), ("c", 60, 20, 1))
    data = _data(run)
    assert [r.name for r in data.slowest] == ["b", "c", "a"]
    assert [r.name for r in _data(run, top=1).slowest] == ["b"]
    assert [r.name for r in _data(run, top=1).failures] == ["b"]
    assert (data.count, data.failed, data.total_ms) == (3, 2, 60)


def test_a_repeated_test_adds_up_its_runs_and_judges_by_the_last() -> None:
    """With ``--repeat`` the runs are one test: time adds up, the last exit status decides."""
    run = _tests(("flaky", 0, 10, 1), ("flaky", 20, 15, 0))
    [result] = _data(run).slowest
    assert (result.runs, result.total_ms, result.passed, result.result) == (2, 25, True, 0)


def test_listed_tests_that_never_ran_are_reported_only_with_a_test_session() -> None:
    """A run with no test session did not mean to run any."""
    run = sample_run()
    run = replace(run, tests=(*run.tests, listed_test("t2"), listed_test("t0")))
    assert _data(run).not_run == ("t0", "t2")
    configured = replace(
        run,
        sessions=tuple(s for s in run.sessions if s.kind != "test"),
        commands=tuple(c for c in run.commands if c.session != "test"),
    )
    assert _data(configured).not_run == ()


def test_the_section_validates(tmp_path: Path) -> None:
    """The written file obeys the published schema."""
    write_report(tmp_path / REPORT_FILE, report_of(failing(sample_run(), "test:2", 1)))
    validate_report(tmp_path / REPORT_FILE)
