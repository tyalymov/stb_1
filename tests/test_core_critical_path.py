"""``core.critical_path`` finds the longest chain of waits in each session, with the reasons."""

from __future__ import annotations

import json
from dataclasses import replace
from graphlib import CycleError
from pathlib import Path

import pytest

from longpole.jsonfields import load_dataclass
from longpole.paths import RootedPath
from longpole.plugins import core_critical_path as cp
from longpole.plugins import engine
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Run
from tests.support.reports import (
    ENRICHERS,
    EPOCH_MS,
    analyzed,
    sample_run,
    session,
    validate_report,
    without_session,
)
from tests.support.runs import analysed, command, listed_test, run_of, target
from tests.support.schemas import report_errors


def _data(run: Run, *, top: int = 10) -> cp.CriticalPathData:
    report = analyzed(run, cp.PLUGIN, top=top)
    status = next(s for s in report.plugins if s.id == "core.critical_path")
    assert status.status == "ok", status.message
    return _read(report)


def _read(report: Report) -> cp.CriticalPathData:
    section = report.sections["core.critical_path"]
    assert section.version == cp.SECTION_VERSION
    return load_dataclass(cp.CriticalPathData, section.data)


def _chains(data: cp.CriticalPathData) -> dict[str, cp.Chain]:
    return {chain.session: chain for chain in data.chains}


def test_the_longest_chain_wins_and_ties_go_to_the_larger_id() -> None:
    """Equal chains give one answer however the input is ordered."""
    assert cp.longest_chain({"a": 5, "b": 5}, {}) == (5, ("b",))
    assert cp.longest_chain({"b": 5, "a": 5}, {}) == (5, ("b",))
    assert cp.longest_chain({}, {}) == (0, ())


def test_a_diamond_takes_the_heavier_side_and_a_tie_takes_the_larger_predecessor() -> None:
    """Of two ways to a node, the one that finishes later is on the chain."""
    waits = {"d": ["b", "c"], "b": ["a"], "c": ["a"]}
    assert cp.longest_chain({"a": 1, "b": 5, "c": 3, "d": 1}, waits) == (7, ("a", "b", "d"))
    assert cp.longest_chain({"a": 1, "b": 3, "c": 3, "d": 1}, waits) == (5, ("a", "c", "d"))


def test_a_cycle_raises() -> None:
    """Only bad data makes one; the plugin must fail rather than loop."""
    with pytest.raises(CycleError):
        cp.longest_chain({"a": 1, "b": 1}, {"a": ["b"], "b": ["a"]})


def test_a_wait_for_a_node_without_weight_is_refused() -> None:
    """A wait must name an action the session has."""
    with pytest.raises(KeyError):
        cp.longest_chain({"a": 1}, {"a": ["gone"]})


def test_the_build_chain_runs_from_the_first_compile_through_every_link() -> None:
    """A compile of 24 ms and three links of 36 ms make the bound of 132 ms."""
    chain = _chains(_data(sample_run()))["build"]
    assert [link.action for link in chain.links] == [
        "compile:a::@1:source:gen_a.c",
        "link:a::@1",
        "link:b::@1",
        "link:c::@1",
    ]
    assert (chain.lower_bound_ms, chain.span_ms, chain.sum_ms) == (132, 1506, 132)
    assert chain.share == pytest.approx(132 / 1506)
    first, _, second, _ = chain.links
    assert (first.target, first.name, first.kind) == ("a", "gen_a.c", "compile")
    assert first.path == RootedPath(root="source", path="gen_a.c")
    assert second.path == RootedPath(root="build", path="libb.dylib")


def test_a_link_says_why_it_waited_and_where_that_was_declared() -> None:
    """The reason of the edge, with the CMakeLists frame, rides on the link."""
    links = _chains(_data(sample_run()))["build"].links
    assert links[0].waited is None
    waited = links[2].waited
    assert waited is not None
    assert waited.text == "b links a (CMakeLists.txt:40 target_link_libraries)"
    assert [(f.file.path, f.line, f.command) for f in waited.at] == [
        ("CMakeLists.txt", 40, "target_link_libraries")
    ]
    assert links[1].waited is not None and "gen_a.c.o" in links[1].waited.text


def test_links_are_contiguous_on_the_model_clock_and_carry_measured_times() -> None:
    """Each link starts where the one before ends; the measured times are kept beside."""
    chain = _chains(_data(sample_run()))["build"]
    assert [link.model_start_ms for link in chain.links] == [0, 24, 60, 96]
    for before, after in zip(chain.links, chain.links[1:], strict=False):
        assert after.model_start_ms == before.model_start_ms + before.weight_ms
        assert after.start_ms >= before.end_ms - 2
    assert chain.links[0].start_ms == EPOCH_MS + 1000
    assert chain.links[0].end_ms == EPOCH_MS + 1024
    assert chain.lower_bound_ms <= chain.span_ms + 2 * len(chain.links)


def test_the_test_session_has_its_own_chain() -> None:
    """A test is an action of its own session; the build's waits do not leak into it."""
    data = _data(sample_run())
    assert [c.session for c in data.chains] == ["build", "test"]
    tests = _chains(data)["test"]
    assert [(link.kind, link.name, link.target) for link in tests.links] == [("test", "t1", None)]
    assert (tests.lower_bound_ms, tests.span_ms) == (50, 60)


def test_tests_that_ran_one_after_another_make_a_serial_chain() -> None:
    """Without ``ctest -j`` each test waited for the one before: a long pole of its own."""
    run = run_of(
        command("test:1", "test", session="test", start=EPOCH_MS, duration=10, test_name="one"),
        command(
            "test:2", "test", session="test", start=EPOCH_MS + 20, duration=30, test_name="two"
        ),
        command(
            "test:3", "test", session="test", start=EPOCH_MS + 60, duration=20, test_name="three"
        ),
        targets=[target("a::@1", "a")],
    )
    run = replace(run, sessions=(session("test", 0, 100),))
    chain = _chains(_data(run))["test"]
    assert [link.name for link in chain.links] == ["one", "two", "three"]
    waited = chain.links[1].waited
    assert waited is not None
    assert waited.text == "ctest ran the tests one after another"
    assert (chain.lower_bound_ms, chain.span_ms) == (60, 100)


def test_a_wait_across_sessions_is_ignored() -> None:
    """A test that reads a program the build wrote waited for the session, not for the link."""
    run = sample_run()
    run = replace(run, tests=(listed_test("t1", "libc.dylib", line=12),))
    graph = analysed(run, *engine.order(ENRICHERS)).graph
    crossing = [
        e.edge for e in graph.edges if e.edge.type == "waited_for" and e.edge.source == "test:t1"
    ]
    assert crossing, "the sample must have a wait that crosses sessions"
    tests = _chains(_data(run))["test"]
    assert [link.action for link in tests.links] == ["test:t1"]
    assert tests.links[0].waited is None
    assert tests.lower_bound_ms == 50


def test_a_link_of_two_commands_weighs_its_span_not_their_sum() -> None:
    """``ar`` then ``ranlib`` with a gap: the action holds the build for the whole span."""
    run = run_of(
        command("build:1", "link", start=EPOCH_MS, duration=10, target="a", outputs=("liba.a",)),
        command("build:2", "link", start=EPOCH_MS + 30, duration=10, target="a"),
        targets=[target("a::@1", "a", artifacts=("liba.a",))],
    )
    run = replace(run, sessions=(session("build", 0, 40),))
    [link] = _chains(_data(run))["build"].links
    assert (link.weight_ms, link.sum_ms) == (40, 20)
    assert link.name == "liba.a"


def test_custom_commands_no_target_claims_are_listed_longest_first() -> None:
    """They sit outside the target graph, so the section names them."""
    run = sample_run()
    extra = command("build:30", "custom", start=EPOCH_MS + 950, duration=45, outputs=("big.txt",))
    run = replace(run, commands=(*run.commands, extra))
    data = _data(run)
    assert [(u.name, u.duration_ms) for u in data.unattributed] == [
        ("big.txt", 45),
        ("gen_a.c", 30),
    ]
    assert [u.name for u in _data(run, top=1).unattributed] == ["big.txt"]


def test_a_run_without_targets_says_why_there_is_no_chain() -> None:
    """No configure was recorded, so no wait could be modeled."""
    run = without_session(sample_run(), "test")
    run = replace(run, targets=replace(run.targets, nodes=(), edges=()))
    data = _data(run)
    assert data.chains == ()
    assert data.unavailable == cp.NO_TARGETS_REASON
    assert "core.summary" in cp.NO_TARGETS_REASON


def test_a_test_only_run_still_gets_its_test_chain() -> None:
    """The target graph gates the build session only."""
    run = without_session(without_session(sample_run(), "build"), "configure")
    run = replace(run, targets=replace(run.targets, nodes=(), edges=()))
    data = _data(run)
    assert data.unavailable is None
    assert [(c.session, [link.kind for link in c.links]) for c in data.chains] == [
        ("test", ["test"])
    ]


def test_actions_of_zero_length_say_so_instead_of_claiming_no_action_ran() -> None:
    """A run whose actions all weigh 0 ms is not a run without actions."""
    run = sample_run()
    run = replace(run, commands=tuple(replace(c, duration_ms=0) for c in run.commands))
    data = _data(run)
    assert data.chains == () and data.unavailable == cp.NO_TIME_REASON


def test_a_run_without_actions_says_so() -> None:
    """Targets alone make no chain."""
    run = replace(sample_run(), commands=(), sessions=())
    data = _data(run)
    assert (data.chains, data.unavailable) == ((), cp.NO_WORK_REASON)


def test_the_section_obeys_the_report_schema(tmp_path: Path) -> None:
    """What the plugin writes is what the published schema describes."""
    write_report(tmp_path / REPORT_FILE, analyzed(sample_run(), cp.PLUGIN))
    validate_report(tmp_path / REPORT_FILE)


def test_a_section_that_breaks_the_schema_is_caught(tmp_path: Path) -> None:
    """The schema is strict about the chains, so a drifting writer fails the test."""
    write_report(tmp_path / REPORT_FILE, analyzed(sample_run(), cp.PLUGIN))
    document = json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))
    data = document["sections"]["core.critical_path"]["data"]
    data["chains"][0]["links"][0]["surprise"] = 1
    assert report_errors(document)
    del data["chains"][0]["links"][0]["surprise"]
    data["chains"][0]["links"][2]["waited"]["facts"] = "none"
    assert report_errors(document)
