"""What the Perfetto trace of the sample run holds: slices, processes, arrows and the path track."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from longpole.cli import main
from longpole.export import export_report
from longpole.plugins import (
    core_critical_path,
    core_perfetto,
    core_sizes,
    core_summary,
    core_timeline,
    core_utilization,
    engine,
)
from longpole.plugins.api import Plugin
from longpole.report import Report, Section
from longpole.store import Store
from tests.support.cmake import CMakeProject
from tests.support.reports import ENRICHERS, analyzed, sample_run

ANALYZERS: tuple[Plugin, ...] = (
    core_summary.PLUGIN,
    core_critical_path.PLUGIN,
    core_utilization.PLUGIN,
    core_sizes.PLUGIN,
    core_timeline.PLUGIN,
)

Event = dict[str, Any]


def _plugins(analyzers: tuple[Plugin, ...]) -> tuple[Plugin, ...]:
    """The whole selection in run order, so ``requires`` can be followed through enrich."""
    return tuple(engine.order([*ENRICHERS, *analyzers, core_perfetto.PLUGIN]))


_PLUGINS = _plugins(ANALYZERS)


def _trace(report: Report) -> dict[str, Any]:
    text, statuses = export_report(report, "perfetto", _PLUGINS)
    assert text is not None
    assert [s.status for s in statuses] == ["ok"]
    return json.loads(text)


def _events(report: Report) -> list[Event]:
    return _trace(report)["traceEvents"]


def _data(report: Report, section: str) -> dict[str, Any]:
    """The JSON data of a section."""
    return cast("dict[str, Any]", report.sections[section].data)


def _sample() -> Report:
    return analyzed(sample_run(), *ANALYZERS)


def _slices(events: list[Event], *, path: bool = False) -> list[Event]:
    """Complete events: the commands, or with ``path`` the critical path track."""
    return [
        e
        for e in events
        if e["ph"] == "X" and (e["cat"] == core_perfetto.CRITICAL_PATH_CATEGORY) == path
    ]


def _names(events: list[Event], kind: str, pid: int | None = None) -> set[str]:
    return {
        e["args"]["name"]
        for e in events
        if e["ph"] == "M" and e["name"] == kind and (pid is None or e["pid"] == pid)
    }


def test_every_command_becomes_a_slice_inside_the_span() -> None:
    """One X event per command, in microseconds from the first start, with outputs in full."""
    report = _sample()
    timeline = _data(report, "core.timeline")
    commands = [c for s in timeline["sessions"] for c in s["commands"]]
    events = _events(report)
    slices = _slices(events)
    assert len(slices) == len(commands) == 11
    end_us = max(c["start_ms"] + c["duration_ms"] for c in commands) * 1000
    origin_us = min(c["start_ms"] for c in commands) * 1000
    for event in slices:
        assert event["ts"] >= 0 and event["ts"] + event["dur"] <= end_us - origin_us
    assert {"gen_a.c", "configure"} <= {e["name"] for e in slices}
    link = next(e for e in slices if e["args"].get("outputs") == ["/b/liba.dylib"])
    assert link["args"]["target"] == "a" and link["args"]["action"].startswith("link:a")


def test_targets_are_processes_and_every_wait_is_one_flow_pair() -> None:
    """Each target has a named process; each wait has a start and a finish with one id."""
    report = _sample()
    events = _events(report)
    assert {"cmake", "critical path", "tests", "a", "b", "c"} <= _names(events, "process_name")
    waits = [w for s in _data(report, "core.timeline")["sessions"] for w in s["waits"]]
    assert waits
    starts = [e for e in events if e["ph"] == "s"]
    finishes = [e for e in events if e["ph"] == "f"]
    assert len(starts) == len(finishes) == len(waits)
    assert {e["id"] for e in starts} == {e["id"] for e in finishes}
    assert "b links a (CMakeLists.txt:40 target_link_libraries)" in {e["name"] for e in starts}


def test_the_critical_path_track_has_one_lane_per_link() -> None:
    """Links are drawn where they ran; each has its own named lane and its reason in args."""
    report = _sample()
    events = _events(report)
    track = _slices(events, path=True)
    chains = _data(report, "core.critical_path")["chains"]
    chain = chains[0]
    assert len(track) == sum(len(c["links"]) for c in chains) == 5, "build chain and test chain"
    assert all(e["pid"] == core_perfetto.CRITICAL_PATH_PID for e in track)
    assert len({e["tid"] for e in track}) == len(track)
    assert _names(events, "thread_name", core_perfetto.CRITICAL_PATH_PID) == {
        e["name"] for e in track
    }
    first = track[0]
    assert first["args"]["weight_ms"] == chain["links"][0]["weight_ms"]
    assert "waited" not in first["args"]
    assert any("target_link_libraries" in e["args"].get("waited", "") for e in track)


def _with_overlap(report: Report) -> Report:
    """The report with two compiles that overlap and one that follows them, outside any action."""
    sections = dict(report.sections)
    data = copy.deepcopy(sections["core.timeline"].data)
    session = cast("dict[str, Any]", data)["sessions"][1]
    base = session["commands"][0]
    for name, offset in (("x", 0), ("y", 10), ("z", 200)):
        session["commands"].append(
            {
                **base,
                "id": f"build:{name}",
                "role": "compile",
                "start_ms": base["start_ms"] + offset,
                "duration_ms": 100,
                "outputs": [],
            }
        )
    sections["core.timeline"] = Section(version=1, data=data)
    return replace(report, sections=sections)


def test_every_flow_start_falls_inside_a_slice_of_its_thread() -> None:
    """A flow start at the very end of a slice binds to nothing in Perfetto."""
    events = _events(_sample())
    slices = _slices(events)
    starts = [e for e in events if e["ph"] == "s"]
    assert starts
    for start in starts:
        assert any(
            s["pid"] == start["pid"]
            and s["tid"] == start["tid"]
            and s["ts"] <= start["ts"] < s["ts"] + max(s["dur"], 1)
            for s in slices
        ), start


def test_threads_of_a_process_never_share_a_number_however_many_lanes() -> None:
    """Numbers come from a counter, so 150 lanes of one role and one more of the next differ."""
    lanes = {(7, "compile", lane) for lane in range(150)} | {(7, "link", 0), (8, "link", 0)}
    tids = core_perfetto._tids(lanes)  # pyright: ignore[reportPrivateUsage]
    assert len({tid for (pid, _, _), tid in tids.items() if pid == 7}) == 151
    assert tids[(8, "link", 0)] == 1


def test_overlapping_commands_of_one_role_take_separate_lanes() -> None:
    """Two commands that overlap land on different threads; a free lane is reused."""
    slices = _slices(_events(_with_overlap(_sample())))
    extra = [e for e in slices if e["name"] == "compile" and "action" not in e["args"]]
    x, y, z = sorted(extra, key=lambda e: e["ts"])
    assert x["tid"] != y["tid"]
    assert z["tid"] == x["tid"]
    assert x["pid"] == core_perfetto.CMAKE_PID


def test_without_core_critical_path_there_is_no_track() -> None:
    """The timeline alone still draws commands and arrows."""
    analyzers = tuple(p for p in ANALYZERS if p.id in ("core.timeline", "core.summary"))
    report = analyzed(sample_run(), *analyzers)
    text, statuses = export_report(report, "perfetto", _plugins(analyzers))
    assert text is not None and statuses[-1].status == "ok"
    events = json.loads(text)["traceEvents"]
    assert _slices(events, path=True) == []
    assert len(_slices(events)) == 11


def test_a_failed_timeline_skips_the_exporter() -> None:
    """``requires`` reaches into the analyze stage: no timeline, no trace."""
    report = _sample()
    failed = tuple(
        replace(p, status="failed") if p.id == "core.timeline" else p for p in report.plugins
    )
    text, statuses = export_report(replace(report, plugins=failed), "perfetto", _PLUGINS)
    assert text is None
    assert [(s.id, s.status) for s in statuses] == [("core.perfetto", "skipped")]


def test_an_unknown_timeline_version_fails_the_exporter() -> None:
    """A trace is not drawn from a guess."""
    report = _sample()
    sections = {**report.sections, "core.timeline": Section(version=9, data={})}
    text, statuses = export_report(replace(report, sections=sections), "perfetto", _PLUGINS)
    assert text is None
    assert statuses[-1].status == "failed"
    assert "core.timeline" in (statuses[-1].message or "")


def test_an_unknown_critical_path_version_only_loses_the_track() -> None:
    """The warning says why the track is missing."""
    report = _sample()
    sections = {**report.sections, "core.critical_path": Section(version=9, data={})}
    text, statuses = export_report(replace(report, sections=sections), "perfetto", _PLUGINS)
    assert text is not None
    status = statuses[-1]
    assert status.status == "ok" and "critical path" in status.warnings[0]


def test_other_formats_are_left_alone() -> None:
    """The plugin does not run for the terminal, so it has no status there."""
    text, statuses = export_report(_sample(), "terminal", _PLUGINS)
    assert text is not None and '"traceEvents"' not in text
    assert statuses == ()


def test_other_data_names_the_build() -> None:
    """The header and the sessions travel with the trace."""
    other = _trace(_sample())["otherData"]
    assert (other["build"], other["key"]) == (
        "2026-12-17_10-15-00.123",
        "2026-12-17_10-14-00.0000_a1b2c3",
    )
    assert (other["build_dir"], other["source_dir"]) == ("/b", "/s")
    assert [s["kind"] for s in other["sessions"]] == ["configure", "build", "test"]
    assert (other["cmake_version"], other["generator"]) == ("4.4.4", "Ninja")


def test_action_ext_is_flattened_into_args() -> None:
    """What a plugin wrote on an action shows as ``ext.<plugin>.<key>``."""
    report = _sample()
    sections = dict(report.sections)
    data = copy.deepcopy(sections["core.timeline"].data)
    action = cast("dict[str, Any]", data)["sessions"][1]["actions"][0]
    action["ext"] = {"acme.sccache": {"hit": True}, "acme.flag": 3}
    sections["core.timeline"] = Section(version=1, data=data)
    events = _events(replace(report, sections=sections))
    args = next(e["args"] for e in _slices(events) if e["args"].get("action") == action["id"])
    assert args["ext.acme.sccache.hit"] is True
    assert args["ext.acme.flag"] == 3


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_trace_has_a_slice_per_command_and_the_path(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real build renders every command; the path track runs from a's generator to c's link."""
    store = tmp_path / "store"
    assert main(["enable", str(chain.build_dir), "--store", str(store)]) == 0
    chain.configure()
    chain.build()
    assert main(["analyze", "--store", str(store)]) == 0
    capsys.readouterr()
    report = Store(store).read_report("latest")
    text, statuses = export_report(report, "perfetto", _PLUGINS)
    assert text is not None and statuses[-1].status == "ok"
    events = json.loads(text)["traceEvents"]
    timeline = _data(report, "core.timeline")
    count = sum(len(s["commands"]) for s in timeline["sessions"])
    assert len(_slices(events)) == count
    names = [e["name"] for e in _slices(events, path=True)]
    assert names[-1] == "c link" and {"a link", "b link"} <= set(names)
    assert len([e for e in events if e["ph"] == "s"]) >= 2
