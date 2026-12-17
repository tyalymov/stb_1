"""``core.schedule`` models waits from files, targets and ctest, each with its reason."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from longpole.enrich import enrich_run
from longpole.enriched import Edge, Enriched
from longpole.plugins import (
    core_actions,
    core_custom,
    core_files,
    core_link_inputs,
    core_schedule,
    core_tests,
)
from longpole.run import Command, Run
from tests.support.runs import (
    CMakeStandIn,
    build_file,
    command,
    run_of,
    target,
    target_edge,
)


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
    assert "reads gen.c, written by custom:build:gen.c" in first.reason.text
    assert _warnings(result) == ()


def _chain() -> Run:
    """A chain: c links b, b links a, a has a custom command; CMake orders c after b after a."""
    return run_of(
        command("build:1", "custom", start=0, duration=10, target="a", outputs=("a.h",)),
        command("build:2", "compile", start=20, target="a", source="a.c", outputs=("a.o",)),
        command("build:3", "link", start=30, target="a", outputs=("liba.a",)),
        command("build:4", "compile", start=50, target="b", source="b.c", outputs=("b.o",)),
        command("build:5", "link", start=60, target="b", outputs=("libb.a",)),
        command("build:6", "compile", start=80, target="c", source="c.c", outputs=("c.o",)),
        command("build:7", "link", start=90, target="c", outputs=("libc.a",)),
        targets=[
            target("a::@1", "a", artifacts=("liba.a",)),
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
        == "CMake orders c after a, through b; custom:build:a.h is a command of a::@1"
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
            command("build:1", "custom", start=0, target="a", outputs=("a.h",)),
            command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
            targets=[target("a::@1", "a"), target("b::@1", "b")],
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
    assert edge.reason.facts == ("target_edge:0",)
    assert edge.reason.at[0].line == 49
    assert waits[("link:b::@1", "link:a::@1")].reason.at[0].line == 40


def test_a_link_waits_through_an_interface_library_to_what_it_is_ordered_after() -> None:
    """R2b: a dependency with no actions is looked through; the chain is in the facts."""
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
                target_edge("depends", "i::@1", "b::@1"),
            ],
        )
    )
    edge = _waits(result)[("link:c::@1", "link:b::@1")]
    assert edge.reason.facts == ("target_edge:0", "target_edge:1")
    assert edge.reason.text.startswith("CMake orders c after b")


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
            edges=[target_edge("links", "c::@1", "b::@1", line=3, command="target_link_libraries")],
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
