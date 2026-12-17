"""``core.utilization`` measures how many commands ran at once in each session."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.jsonfields import load_dataclass
from longpole.plugins import core_utilization as cu
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Host, Run, SessionKind
from tests.support.reports import EPOCH_MS, analyzed, sample_run, session, validate_report
from tests.support.runs import command, run_of
from tests.support.schemas import report_errors


def _read(report: Report) -> cu.UtilizationData:
    section = report.sections["core.utilization"]
    assert section.version == cu.SECTION_VERSION
    return load_dataclass(cu.UtilizationData, section.data)


def _data(run: Run) -> cu.UtilizationData:
    report = analyzed(run, cu.PLUGIN)
    status = next(s for s in report.plugins if s.id == "core.utilization")
    assert status.status == "ok", status.message
    return _read(report)


def _build(*spans: tuple[int, int], role: str = "custom", kind: SessionKind = "build") -> Run:
    """A run whose one session holds a leaf command for each ``(start, duration)``."""
    commands = [
        command(f"{kind}:{i}", role, session=kind, start=EPOCH_MS + start, duration=duration)
        for i, (start, duration) in enumerate(spans, start=1)
    ]
    run = run_of(*commands)
    return replace(run, sessions=(session(kind, 0, 1000),))


def _only(run: Run) -> cu.SessionUtilization:
    [result] = _data(run).sessions
    return result


def test_overlapping_commands_count_as_parallel() -> None:
    """Two commands overlapping for five of fifteen milliseconds: peak 2, average 4/3, tail 10."""
    result = _only(_build((0, 10), (5, 10)))
    assert result.peak_parallelism == 2
    assert result.active_ms == 15
    assert result.idle_ms == 0
    assert result.tail_ms == 10
    assert result.tail_share == pytest.approx(10 / 15)
    assert result.average_parallelism == pytest.approx(20 / 15)


def test_gaps_between_commands_are_idle_not_active() -> None:
    """Time with nothing running is idle; a command that starts as another ends does not overlap."""
    result = _only(_build((0, 10), (10, 10), (30, 5)))
    assert result.peak_parallelism == 1
    assert result.active_ms == 25
    assert result.idle_ms == 10
    assert result.tail_share == 1.0


def test_wrapper_commands_are_ignored() -> None:
    """The build wrapper encloses everything and would otherwise double every count."""
    run = _build((100, 10))
    wrapper = command("build:0", "build", start=EPOCH_MS, duration=1000)
    result = _only(replace(run, commands=(wrapper, *run.commands)))
    assert result.peak_parallelism == 1
    assert result.active_ms == 10


def test_the_sample_build_is_serial_on_eight_cores() -> None:
    """The sample build never overlaps commands, and the text says how little of the machine ran."""
    build = next(s for s in _data(sample_run()).sessions if s.kind == "build")
    assert build.cpu_count == 8
    assert build.peak_parallelism == 1
    assert build.average_parallelism == 1.0
    assert build.tail_share == 1.0
    assert "At most 1 of 8 cores" in build.recommendation
    assert "100% of the active time ran a single command" in build.recommendation


def test_each_session_that_ran_work_has_an_entry_but_configure_has_none() -> None:
    """Configure is serial by nature; build and test are measured on their own."""
    assert [s.kind for s in _data(sample_run()).sessions] == ["build", "test"]


def test_cpu_count_falls_back_to_the_host_description() -> None:
    """Without a recorded core count the host description supplies it."""
    run = _build((0, 10))
    [recorded] = run.sessions
    host = Host(
        os_name=None,
        os_version=None,
        hostname=None,
        processor_name=None,
        logical_cpus=12,
        physical_cpus=None,
        total_memory_mib=None,
        extra={},
    )
    bare = replace(recorded, environment=replace(recorded.environment, cpu_count=None))
    with_host = replace(run, sessions=(replace(bare, host=host),))
    assert _only(with_host).cpu_count == 12
    without = _only(replace(run, sessions=(bare,)))
    assert without.cpu_count is None
    assert without.recommendation.startswith("Peak 1 concurrent commands")


def test_a_peak_at_the_core_count_says_more_jobs_would_not_help() -> None:
    """Eight commands at once on eight cores means hardware is the limit."""
    result = _only(_build(*[(0, 10)] * 8))
    assert result.peak_parallelism == 8
    assert "more jobs would not help" in result.recommendation


def test_a_session_of_wrappers_or_instant_commands_has_no_entry() -> None:
    """There is nothing to measure, so there is nothing to say."""
    assert _data(_build((0, 1000), role="build")).sessions == ()
    assert _data(_build((5, 0))).sessions == ()


def test_the_section_validates_and_survives_a_round_trip(tmp_path: Path) -> None:
    """The written file obeys the published schema and reads back to the same data."""
    report = analyzed(sample_run(), cu.PLUGIN)
    write_report(tmp_path, report)
    validate_report(tmp_path)
    document = json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))
    assert _read(report) == load_dataclass(
        cu.UtilizationData, document["sections"]["core.utilization"]["data"]
    )


def test_a_negative_count_is_refused_by_the_schema(tmp_path: Path) -> None:
    """The schema is strict about the numbers."""
    report = analyzed(sample_run(), cu.PLUGIN)
    write_report(tmp_path, report)
    document = json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))
    document["sections"]["core.utilization"]["data"]["sessions"][0]["idle_ms"] = -1
    assert report_errors(document) != []
