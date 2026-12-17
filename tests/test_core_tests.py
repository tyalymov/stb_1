"""``core.tests`` ties test actions to the ``add_test`` line and to the program's target."""

from __future__ import annotations

from pathlib import Path

from longpole.enrich import enrich_run
from longpole.enriched import Enriched
from longpole.plugins import core_actions, core_files, core_tests
from longpole.run import Run
from tests.support.runs import CMakeStandIn, command, listed_test, run_of, target

APP = target("app::@1", "app", type_="EXECUTABLE", artifacts=("app",))


def _enrich(run: Run) -> Enriched:
    plugins = [CMakeStandIn(), core_actions.PLUGIN, core_files.PLUGIN, core_tests.PLUGIN]
    return enrich_run(run, plugins, store_root=Path("/nowhere"))


def _own(result: Enriched, type_: str) -> dict[tuple[str, str], tuple[str, tuple[str, ...]]]:
    return {
        (e.edge.source, e.edge.target): (e.edge.origin, e.edge.reason.facts)
        for e in result.graph.edges
        if e.edge.type == type_ and e.by == "core.tests"
    }


def test_a_test_running_a_built_program_belongs_to_its_target_and_reads_it() -> None:
    """The listing's program is the target's artifact: matched, with the test as a fact."""
    result = _enrich(
        run_of(
            command("test:1", "test", session="test", test_name="smoke"),
            targets=[APP],
            tests=[listed_test("smoke", "app", line=12)],
        )
    )
    facts = ("test:smoke", "target:app::@1")
    assert _own(result, "belongs_to") == {("test:smoke", "target:app::@1"): ("matched", facts)}
    assert _own(result, "reads") == {("file:build:app", "test:smoke"): ("matched", ("test:smoke",))}


def test_a_script_test_belongs_to_no_target_and_reads_no_program() -> None:
    """A program that no target produces gives neither edge."""
    result = _enrich(
        run_of(
            command("test:1", "test", session="test", test_name="script"),
            targets=[APP],
            tests=[listed_test("script", "check.sh", line=13), listed_test("bare")],
        )
    )
    assert _own(result, "belongs_to") == {}
    assert _own(result, "reads") == {}


def test_defined_in_points_at_the_add_test_frame() -> None:
    """The edge goes to CMakeLists.txt; its reason carries the frame for the line number."""
    result = _enrich(
        run_of(
            command("test:1", "test", session="test", test_name="smoke"),
            tests=[listed_test("smoke", line=12)],
        )
    )
    (edge,) = (e for e in result.graph.edges if e.edge.type == "defined_in")
    assert (edge.edge.source, edge.edge.target) == ("test:smoke", "file:source:CMakeLists.txt")
    assert (edge.edge.origin, edge.edge.reason.facts) == ("measured", ("test:smoke",))
    (frame,) = edge.edge.reason.at
    assert (frame.file.path, frame.line, frame.command) == ("CMakeLists.txt", 12, "add_test")
    assert edge.by == "core.tests"


def test_a_test_that_ran_without_a_listing_entry_warns_and_gets_no_edge() -> None:
    """Only the listing says where a test is defined."""
    result = _enrich(run_of(command("test:1", "test", session="test", test_name="ghost")))
    assert _own(result, "defined_in") == {}
    (status,) = [s for s in result.plugins if s.id == "core.tests"]
    assert status.status == "ok"
    assert status.warnings == ("test ghost ran but is not in the test listing",)


def test_a_listed_test_that_did_not_run_makes_no_node_and_no_warning() -> None:
    """The listing alone adds nothing to the graph."""
    result = _enrich(run_of(targets=[APP], tests=[listed_test("later", "app", line=14)]))
    assert [e.node.id for e in result.graph.nodes if e.node.id.startswith("test:")] == []
    (status,) = [s for s in result.plugins if s.id == "core.tests"]
    assert status.warnings == ()
