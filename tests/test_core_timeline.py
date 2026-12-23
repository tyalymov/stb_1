"""``core.timeline`` projects every command, action and wait of the run."""

from __future__ import annotations

from pathlib import Path

import pytest

from longpole.core.analysis import timeline as tl
from longpole.errors import PluginError
from longpole.jsonfields import load_dataclass
from longpole.plugins import engine
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Run
from tests.support.reports import (
    BUILDERS,
    report_of,
    sample_run,
    validate_report,
)


def _read(report: Report) -> tl.TimelineData:
    section = report.sections["core.timeline"]
    assert section.version == tl.SECTION_VERSION
    return load_dataclass(tl.TimelineData, section.data)


def _data(run: Run) -> tl.TimelineData:
    report = report_of(run, tl.PLUGIN)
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


def test_a_selection_without_schedule_is_refused_since_the_timeline_reads_the_waits() -> None:
    """The waits are part of the section, so their writer must be selected."""
    plugins = [p for p in BUILDERS if p.id != "core.schedule"]
    with pytest.raises(
        PluginError,
        match=r'plugin core\.timeline reads "waited_for", which no selected plugin writes',
    ):
        engine.order([*plugins, tl.PLUGIN])


def test_the_section_validates(tmp_path: Path) -> None:
    """The written file obeys the published schema."""
    write_report(tmp_path / REPORT_FILE, report_of(sample_run(), tl.PLUGIN))
    validate_report(tmp_path / REPORT_FILE)
