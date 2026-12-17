"""``core.schedule`` models waits from files, targets and ctest, each with its reason."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from longpole.enrich import enrich_run
from longpole.enriched import Edge, Enriched, PluginNode, Reason
from longpole.plugins import (
    core_actions,
    core_custom,
    core_files,
    core_link_inputs,
    core_schedule,
    core_tests,
)
from longpole.plugins.api import EnrichContext
from longpole.run import Command, Run
from tests.support.runs import (
    CMakeStandIn,
    build_file,
    command,
    run_of,
    target,
    target_edge,
)


@dataclass
class _Acme:
    """A plugin with a step of its own that reads and writes a file the core plugins know."""

    reason: Reason
    id: str = "acme"
    requires: tuple[str, ...] = ("core.files",)
    version: str = "1"
    api_version: int = 1

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        step = "acme.step:1"
        ctx.add_node(PluginNode(id=step, type="acme.step", attrs={}))
        file = ctx.file(build_file("liba.a"))
        ctx.add_edge("writes", step, file, origin="modeled", reason=self.reason)
        ctx.add_edge("reads", file, step, origin="modeled", reason=self.reason)
        return ()


def _enrich(run: Run) -> Enriched:
    plugins = [
        CMakeStandIn(),
        core_actions.PLUGIN,
        core_files.PLUGIN,
        core_link_inputs.PLUGIN,
        core_custom.PLUGIN,
        core_tests.PLUGIN,
        core_schedule.PLUGIN,
    ]
    return enrich_run(run, plugins, store_root=Path("/nowhere"))


def _waits(result: Enriched) -> dict[tuple[str, str], Edge]:
    return {
        (e.edge.source, e.edge.target): e.edge
        for e in result.graph.edges
        if e.edge.type == "waited_for"
    }


def _warnings(result: Enriched) -> tuple[str, ...]:
    (status,) = [s for s in result.plugins if s.id == "core.schedule"]
    assert status.status == "ok"
    return status.warnings


def _generated(id_: str, source: str, **kwargs: object) -> Command:
    """A compile of a file the build generated, so its source is in the build tree."""
    return replace(
        command(id_, "compile", source="unused.c", **kwargs),  # type: ignore[arg-type]
        source=build_file(source),
    )


def test_a_compile_waits_for_the_custom_that_made_its_source_and_a_link_for_its_objects() -> None:
    """R1: reads and writes of one file give a wait, with the commands of both edges as facts."""
    result = _enrich(
        run_of(
            command("build:1", "custom", start=0, outputs=("gen.c",)),
            _generated("build:2", "gen.c", start=20, target="a", outputs=("gen.o",)),
            command("build:3", "link", start=40, target="a", outputs=("liba.a",)),
            targets=[target("a::@1", "a", artifacts=("liba.a",), generated=("gen.c",))],
        )
    )
    compile_ = "compile:a::@1:build:gen.c"
    waits = _waits(result)
    assert set(waits) == {
        (compile_, "custom:build:gen.c"),
        ("link:a::@1", compile_),
    }
    first = waits[(compile_, "custom:build:gen.c")]
    assert first.origin == "modeled"
    assert first.reason.facts == ("command:build:2", "command:build:1")
    assert first.reason.text == "compile gen.c reads gen.c, written by custom command gen.c"
    assert _warnings(result) == ()


def _chain() -> Run:
    """A chain: c links b, b links a, a has a custom command; CMake orders c after b after a."""
    return run_of(
        command("build:1", "custom", start=0, duration=10, outputs=("a.h",)),
        command("build:2", "compile", start=20, target="a", source="a.c", outputs=("a.o",)),
        command("build:3", "link", start=30, target="a", outputs=("liba.a",)),
        command("build:4", "compile", start=50, target="b", source="b.c", outputs=("b.o",)),
        command("build:5", "link", start=60, target="b", outputs=("libb.a",)),
        command("build:6", "compile", start=80, target="c", source="c.c", outputs=("c.o",)),
        command("build:7", "link", start=90, target="c", outputs=("libc.a",)),
        targets=[
            target("a::@1", "a", artifacts=("liba.a",), generated=("a.h",)),
            target("b::@1", "b", artifacts=("libb.a",)),
            target("c::@1", "c", artifacts=("libc.a",)),
        ],
        edges=[
            target_edge("links", "c::@1", "b::@1", line=49, command="target_link_libraries"),
            target_edge("depends", "c::@1", "b::@1"),
            target_edge("links", "b::@1", "a::@1", line=40, command="target_link_libraries"),
            target_edge("depends", "b::@1", "a::@1"),
        ],
    )


def test_a_compile_waits_for_the_custom_of_a_target_it_is_ordered_after_transitively() -> None:
    """R2a: c is ordered after a through b; the reason holds the chain and the nearest call."""
    waits = _waits(_enrich(_chain()))
    edge = waits[("compile:c::@1:source:c.c", "custom:build:a.h")]
    assert (
        edge.reason.text
        == "CMake orders c after a, through b; custom command a.h is a command of a"
    )
    assert edge.reason.facts == (
        "target_edge:1",
        "target_edge:3",
        "target_edge:0",
        "command:build:1",
    )
    assert [(f.line, f.command) for f in edge.reason.at] == [(49, "target_link_libraries")]
    assert ("compile:b::@1:source:b.c", "custom:build:a.h") in waits


def test_a_dependency_that_only_depends_has_no_call_to_point_at() -> None:
    """R2a: with no links, orders or compiles_with edge the reason says CMake orders it."""
    result = _enrich(
        run_of(
            command("build:1", "custom", start=0, outputs=("a.h",)),
            command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
            targets=[target("a::@1", "a", generated=("a.h",)), target("b::@1", "b")],
            edges=[target_edge("depends", "b::@1", "a::@1")],
        )
    )
    edge = _waits(result)[("compile:b::@1:source:b.c", "custom:build:a.h")]
    assert edge.reason.text.startswith("CMake orders b after a;")
    assert edge.reason.at == ()


def test_a_link_waits_for_the_link_of_a_dependency_and_names_the_call() -> None:
    """R2b: the reason is the target edge, printed with its CMakeLists.txt line."""
    waits = _waits(_enrich(_chain()))
    edge = waits[("link:c::@1", "link:b::@1")]
    assert edge.reason.text == "c links b (CMakeLists.txt:49 target_link_libraries)"
    assert edge.reason.facts == ("target_edge:1", "target_edge:0")
    assert edge.reason.at[0].line == 49
    assert waits[("link:b::@1", "link:a::@1")].reason.at[0].line == 40


def test_a_link_waits_for_a_dependency_that_only_the_depends_edge_names() -> None:
    """R2b: the File API gives an interface library no ``depends``, so the link has that edge."""
    result = _enrich(
        run_of(
            command("build:1", "link", start=0, target="b", outputs=("libb.a",)),
            command("build:2", "link", start=20, target="c", outputs=("libc.a",)),
            targets=[
                target("b::@1", "b", artifacts=("libb.a",)),
                target("i::@1", "i", type_="INTERFACE_LIBRARY"),
                target("c::@1", "c", artifacts=("libc.a",)),
            ],
            edges=[
                target_edge("links", "c::@1", "i::@1", line=7, command="target_link_libraries"),
                target_edge("links", "i::@1", "b::@1"),
                target_edge("depends", "c::@1", "b::@1"),
            ],
        )
    )
    edge = _waits(result)[("link:c::@1", "link:b::@1")]
    assert edge.reason.facts == ("target_edge:2",)
    assert edge.reason.text == "CMake orders c after b"


def test_a_link_with_no_depends_edge_waits_for_no_link() -> None:
    """R2b: links and orders edges only explain; without ``depends`` nothing is ordered."""
    result = _enrich(
        run_of(
            command("build:1", "link", start=0, target="b", outputs=("libb.a",)),
            command("build:2", "link", start=20, target="c", outputs=("libc.a",)),
            targets=[target("b::@1", "b"), target("c::@1", "c")],
            edges=[target_edge("links", "c::@1", "b::@1")],
        )
    )
    assert _waits(result) == {}


def _events(*, event_start: int) -> Run:
    """Target b has a link at 40..50 and a build event; target a, its dependency, has a command."""
    return run_of(
        command("build:1", "custom", start=0, duration=10, outputs=("a.h",)),
        command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
        command("build:3", "link", start=40, duration=10, target="b", outputs=("libb.a",)),
        command(
            "build:4", "custom", start=event_start, duration=5, target="b", outputs=("b.stamp",)
        ),
        command("build:5", "custom", start=0, duration=10, target="a", outputs=("a.stamp",)),
        targets=[
            target("a::@1", "a", generated=("a.h",)),
            target("b::@1", "b", artifacts=("libb.a",)),
        ],
        edges=[target_edge("depends", "b::@1", "a::@1")],
    )


def test_a_compile_does_not_wait_for_the_build_event_of_a_dependency() -> None:
    """Ninja runs PRE_LINK and POST_BUILD in the link edge, so a compile is not ordered after."""
    waits = _waits(_enrich(_events(event_start=60)))
    compile_ = "compile:b::@1:source:b.c"
    assert (compile_, "custom:build:a.h") in waits
    assert (compile_, "custom:build:a.stamp") not in waits


def test_a_compile_does_not_wait_for_a_build_event_of_its_own_target() -> None:
    """The event runs in the link edge, so there is no wait to propose and none to drop."""
    result = _enrich(_events(event_start=60))
    assert ("compile:b::@1:source:b.c", "custom:build:b.stamp") not in _waits(result)
    assert _warnings(result) == ()


def test_a_compile_waits_for_every_command_of_a_utility_target() -> None:
    """A utility target has nothing but commands, and Ninja orders a compile after all of them."""
    run = run_of(
        command("build:1", "custom", start=0, target="u", outputs=("u.stamp",)),
        command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
        targets=[target("u::@1", "u", type_="UTILITY"), target("b::@1", "b")],
        edges=[target_edge("depends", "b::@1", "u::@1")],
    )
    assert ("compile:b::@1:source:b.c", "custom:build:u.stamp") in _waits(_enrich(run))


def test_a_link_waits_for_a_pre_link_command_of_its_target() -> None:
    """A build event that ended before the link started is something the link waits for."""
    waits = _waits(_enrich(_events(event_start=10)))
    edge = waits[("link:b::@1", "custom:build:b.stamp")]
    assert edge.reason.text == "custom command b.stamp is a build event of b, run before its link"
    assert edge.reason.facts == ("command:build:4", "target:b::@1")


def test_a_build_event_after_the_link_waits_for_it_and_one_before_does_not() -> None:
    """Only the direction the measured times allow is proposed."""
    after = _waits(_enrich(_events(event_start=60)))
    assert ("custom:build:b.stamp", "link:b::@1") in after
    assert ("link:b::@1", "custom:build:b.stamp") not in after
    before = _waits(_enrich(_events(event_start=10)))
    assert ("link:b::@1", "custom:build:b.stamp") in before
    assert ("custom:build:b.stamp", "link:b::@1") not in before


def test_a_custom_command_waits_for_what_the_targets_of_its_target_end_with() -> None:
    """Ninja gives a custom command the outputs of the targets its target is ordered after."""
    result = _enrich(
        run_of(
            command("build:1", "link", start=0, target="a", outputs=("liba.a",)),
            command("build:2", "custom", start=20, outputs=("gen.c",)),
            targets=[
                target("a::@1", "a", artifacts=("liba.a",)),
                target("b::@1", "b", generated=("gen.c",)),
            ],
            edges=[target_edge("depends", "b::@1", "a::@1")],
        )
    )
    edge = _waits(result)[("custom:build:gen.c", "link:a::@1")]
    assert edge.reason.text == "CMake orders b after a; custom command gen.c is a command of b"
    assert edge.reason.facts == ("target_edge:0", "command:build:2")


def test_a_node_of_another_plugin_that_reads_or_writes_a_file_is_not_waited_for() -> None:
    """Any plugin may add ``reads`` and ``writes``; core.schedule models actions only."""
    run = run_of(
        command("build:1", "compile", start=0, target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        targets=[target("a::@1", "a", artifacts=("liba.a",))],
    )
    fact = Reason(text="acme says so", facts=("command:build:1",))
    result = enrich_run(
        run,
        [
            CMakeStandIn(),
            core_actions.PLUGIN,
            core_files.PLUGIN,
            _Acme(fact),
            core_link_inputs.PLUGIN,
            core_custom.PLUGIN,
            core_tests.PLUGIN,
            core_schedule.PLUGIN,
        ],
        store_root=Path("/nowhere"),
    )
    assert {s.id: s.status for s in result.plugins}["core.schedule"] == "ok"
    assert set(_waits(result)) == {("link:a::@1", "compile:a::@1:source:a.c")}


def test_a_build_event_waits_for_the_link_of_its_target() -> None:
    """R2c: a custom command that names its target and ran after the link is a POST_BUILD."""
    result = _enrich(
        run_of(
            command("build:1", "link", start=0, target="a", outputs=("liba.a",)),
            command("build:2", "custom", start=20, target="a", outputs=("a.stamp",)),
            targets=[target("a::@1", "a", artifacts=("liba.a",))],
        )
    )
    edge = _waits(result)[("custom:build:a.stamp", "link:a::@1")]
    assert edge.reason.facts == ("command:build:2", "target:a::@1")


def _tests(second_start: int) -> Run:
    return run_of(
        command("test:1", "test", session="test", start=0, test_name="one"),
        command("test:2", "test", session="test", start=second_start, test_name="two"),
        command("test:3", "test", session="test", start=40, test_name="three"),
    )


def test_tests_that_never_overlapped_wait_for_each_other_in_order() -> None:
    """R3: ctest without -j; each test waits for the one that started before it."""
    result = _enrich(_tests(20))
    waits = _waits(result)
    assert set(waits) == {("test:two", "test:one"), ("test:three", "test:two")}
    assert waits[("test:two", "test:one")].reason.text == "ctest ran the tests one after another"


def test_tests_that_overlapped_wait_for_nothing() -> None:
    """R3: with ctest -j the order says nothing."""
    assert _waits(_enrich(_tests(5))) == {}


def test_a_file_reason_beats_a_target_reason_for_the_same_pair() -> None:
    """A compile of its own target's generated source: the file is the better reason."""
    result = _enrich(
        run_of(
            command("build:1", "custom", start=0, outputs=("gen.c",)),
            _generated("build:2", "gen.c", start=20, target="a", outputs=("gen.o",)),
            targets=[target("a::@1", "a", generated=("gen.c",))],
        )
    )
    edge = _waits(result)[("compile:a::@1:build:gen.c", "custom:build:gen.c")]
    assert " reads gen.c, written by " in edge.reason.text


def test_a_wait_that_the_measured_times_rule_out_is_dropped_with_a_warning() -> None:
    """The model over-approximates; c's link started before b's ended, so there is no wait."""
    result = _enrich(
        run_of(
            command("build:1", "link", start=0, duration=100, target="b", outputs=("libb.a",)),
            command("build:2", "link", start=20, target="c", outputs=("libc.a",)),
            targets=[
                target("b::@1", "b", artifacts=("libb.a",)),
                target("c::@1", "c", artifacts=("libc.a",)),
            ],
            edges=[
                target_edge("links", "c::@1", "b::@1", line=3, command="target_link_libraries"),
                target_edge("depends", "c::@1", "b::@1"),
            ],
        )
    )
    assert _waits(result) == {}
    assert _warnings(result) == ("1 target waits dropped: the measured times rule them out",)


def test_a_cycle_is_broken_with_a_warning() -> None:
    """Two compiles that read each other's output cannot both wait; one edge goes."""
    result = _enrich(
        run_of(
            _generated("build:1", "y.c", target="a", outputs=("x.c",), duration=0),
            _generated("build:2", "x.c", target="a", outputs=("y.c",), duration=0),
            targets=[target("a::@1", "a")],
        )
    )
    assert len(_waits(result)) == 1
    (warning,) = _warnings(result)
    assert warning.endswith("dropped: it closes a cycle")


def test_every_wait_is_modeled_and_its_facts_resolve() -> None:
    """The graph checks facts when an edge is added, so reaching the end proves they resolve."""
    result = _enrich(_chain())
    edges = _waits(result)
    assert edges
    assert {e.origin for e in edges.values()} == {"modeled"}
    assert all(e.reason.facts for e in edges.values())
