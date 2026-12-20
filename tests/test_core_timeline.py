"""``core.timeline`` projects every command, action and wait of the run."""

from __future__ import annotations

from pathlib import Path

from longpole.analyze import analyze_run
from longpole.enrich import enrich_run
from longpole.graph import ExecutionGraph
from longpole.jsonfields import load_dataclass
from longpole.plugins import core_timeline as tl
from longpole.plugins import engine
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Run
from tests.support.reports import (
    ENRICHERS,
    analyzed,
    enriched_of,
    header_of,
    sample_run,
    validate_report,
)


def _read(report: Report) -> tl.TimelineData:
    section = report.sections["core.timeline"]
    assert section.version == tl.SECTION_VERSION
    return load_dataclass(tl.TimelineData, section.data)


def _data(run: Run) -> tl.TimelineData:
    report = analyzed(run, tl.PLUGIN)
    status = next(s for s in report.plugins if s.id == "core.timeline")
    assert status.status == "ok", status.message
    return _read(report)


def _session(data: tl.TimelineData, kind: str) -> tl.SessionTimeline:
    return next(s for s in data.sessions if s.kind == kind)


def test_every_command_is_present_by_session_and_in_start_order() -> None:
    """Wrappers too: a timeline draws them as the session's span."""
    data = _data(sample_run())
    assert [s.kind for s in data.sessions] == ["configure", "build", "test"]
    build = _session(data, "build")
    assert [c.id for c in build.commands][:2] == ["build:0", "build:1"]
    assert len(build.commands) == 8
    assert [c.start_ms for c in build.commands] == sorted(c.start_ms for c in build.commands)
    assert (build.cmake_version, build.generator) == ("4.4.4", "Ninja")
    compile_ = next(c for c in build.commands if c.id == "build:2")
    assert (compile_.role, compile_.duration_ms, compile_.result) == ("compile", 24, 0)
    assert [o.path.path for o in compile_.outputs] == ["CMakeFiles/a.dir/gen_a.c.o"]
    assert data.targets == ("a", "b", "c")


def test_commands_are_grouped_into_actions_with_targets_and_names() -> None:
    """A link names its output, a compile its source."""
    actions = {a.id: a for a in _session(_data(sample_run()), "build").actions}
    link = actions["link:b::@1"]
    assert (link.kind, link.target, link.name, link.commands) == (
        "link",
        "b",
        "libb.dylib",
        ("build:5",),
    )
    assert actions["compile:a::@1:source:gen_a.c"].name == "gen_a.c"


def test_waits_are_carried_with_their_reason_by_waiter_session() -> None:
    """Each wait is in the session of its waiter."""
    data = _data(sample_run())
    waits = {(w.waiter, w.waited): w.reason for w in _session(data, "build").waits}
    assert (
        waits[("link:c::@1", "link:b::@1")] == "c links b (CMakeLists.txt:41 target_link_libraries)"
    )
    assert _session(data, "configure").waits == ()


def test_a_run_without_schedule_still_has_a_timeline_without_waits() -> None:
    """Waits are optional; the commands are not."""
    plugins = [p for p in ENRICHERS if p.id != "core.schedule"]
    enriched = enrich_run(sample_run(), engine.order(plugins), store_root=Path("/nowhere"))
    report = analyze_run(
        enriched, engine.order([*plugins, tl.PLUGIN]), top=10, header=header_of(enriched.run)
    )
    build = _session(_read(report), "build")
    assert build.waits == ()
    assert len(build.commands) == 8


def test_ext_of_an_action_is_carried() -> None:
    """What another plugin wrote on an action rides along, by plugin id."""
    run = sample_run()
    enriched = enriched_of(run)
    graph = ExecutionGraph.load(enriched)
    assert graph.ext("link:b::@1") == {}
    assert _session(_data(run), "build").actions[0].ext == {}


def test_the_section_validates(tmp_path: Path) -> None:
    """The written file obeys the published schema."""
    write_report(tmp_path / REPORT_FILE, analyzed(sample_run(), tl.PLUGIN))
    validate_report(tmp_path / REPORT_FILE)
