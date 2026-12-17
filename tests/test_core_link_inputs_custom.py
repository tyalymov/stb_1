"""``core.link_inputs`` and ``core.custom`` join links and custom commands to their targets."""

from __future__ import annotations

import time
from pathlib import Path

from longpole.enrich import enrich_run
from longpole.enriched import Enriched
from longpole.plugins import (
    core_actions,
    core_custom,
    core_files,
    core_link_inputs,
    core_schedule,
    core_tests,
)
from longpole.run import Run
from tests.support.runs import CMakeStandIn, command, run_of, target


def _enrich(run: Run) -> Enriched:
    plugins = [
        CMakeStandIn(),
        core_actions.PLUGIN,
        core_files.PLUGIN,
        core_link_inputs.PLUGIN,
        core_custom.PLUGIN,
    ]
    return enrich_run(run, plugins, store_root=Path("/nowhere"))


def _edges(
    result: Enriched, type_: str, by: str
) -> dict[tuple[str, str], tuple[str, tuple[str, ...]]]:
    return {
        (e.edge.source, e.edge.target): (e.edge.origin, e.edge.reason.facts)
        for e in result.graph.edges
        if e.edge.type == type_ and e.by == by
    }


def test_a_link_reads_the_objects_its_own_target_compiled() -> None:
    """Matched from the target of each command, not from the link's command line."""
    result = _enrich(
        run_of(
            command("build:1", "compile", target="a", source="x.c", outputs=("x.o",)),
            command("build:2", "compile", target="a", source="y.c", outputs=("y.o",)),
            command("build:3", "link", start=50, target="a", outputs=("liba.a",)),
            targets=[target("a::@1", "a", artifacts=("liba.a",))],
        )
    )
    link = "link:a::@1"
    facts = {
        "file:build:x.o": ("command:build:1", "command:build:3"),
        "file:build:y.o": ("command:build:2", "command:build:3"),
    }
    assert _edges(result, "reads", "core.link_inputs") == {
        (file, link): ("matched", fact) for file, fact in facts.items()
    }


def test_objects_of_another_target_are_not_guessed() -> None:
    """An OBJECT library's objects reach a link only through a fact the run lacks."""
    result = _enrich(
        run_of(
            command("build:1", "compile", target="obj", source="o.c", outputs=("o.o",)),
            command("build:2", "link", start=50, target="a", outputs=("a.out",)),
            targets=[target("o::@1", "obj"), target("a::@2", "a")],
        )
    )
    assert _edges(result, "reads", "core.link_inputs") == {}


def test_a_custom_command_naming_its_target_is_measured() -> None:
    """A build-event snippet carries the target name."""
    result = _enrich(
        run_of(
            command("build:1", "custom", target="a", outputs=("post.txt",)),
            targets=[target("a::@1", "a")],
        )
    )
    assert _edges(result, "belongs_to", "core.custom") == {
        ("custom:build:post.txt", "target:a::@1"): ("measured", ("command:build:1",))
    }


def test_a_custom_command_making_a_generated_source_is_matched() -> None:
    """No target in the snippet; the target lists the output as a generated source."""
    result = _enrich(
        run_of(
            command("build:1", "custom", outputs=("gen.c",)),
            targets=[target("a::@1", "a", generated=("gen.c",))],
        )
    )
    assert _edges(result, "belongs_to", "core.custom") == {
        ("custom:build:gen.c", "target:a::@1"): (
            "matched",
            ("command:build:1", "target:a::@1"),
        )
    }


def test_a_custom_command_shared_by_two_targets_belongs_to_both() -> None:
    """One edge per target that lists the file."""
    result = _enrich(
        run_of(
            command("build:1", "custom", outputs=("gen.h",)),
            targets=[
                target("a::@1", "a", generated=("gen.h",)),
                target("b::@2", "b", generated=("gen.h",)),
            ],
        )
    )
    assert {t for _, t in _edges(result, "belongs_to", "core.custom")} == {
        "target:a::@1",
        "target:b::@2",
    }


def test_an_unmatched_custom_command_has_no_edge() -> None:
    """Nothing says whose it is, so nothing is claimed."""
    result = _enrich(
        run_of(
            command("build:1", "custom", outputs=("stray.txt",)),
            command("build:2", "custom"),
            targets=[target("a::@1", "a", generated=("gen.c",))],
        )
    )
    assert _edges(result, "belongs_to", "core.custom") == {}


def test_a_custom_command_behind_a_custom_target_is_matched_through_its_rule_file() -> None:
    """The target lists ``hdr.h.rule`` and not ``hdr.h``; the ``.rule`` names the output."""
    result = _enrich(
        run_of(
            command("build:1", "custom", outputs=("sub/hdr.h",)),
            targets=[
                target("h::@1", "headers", type_="UTILITY", generated=("sub/hdr.h.rule",)),
                target("o::@2", "other", generated=("hdr.h.rule",)),
            ],
        )
    )
    assert _edges(result, "belongs_to", "core.custom") == {
        ("custom:build:sub/hdr.h", "target:h::@1"): (
            "matched",
            ("command:build:1", "target:h::@1"),
        )
    }
    [edge] = [e for e in result.graph.edges if e.by == "core.custom"]
    assert "lists sub/hdr.h.rule as a source" in edge.edge.reason.text


def test_a_target_listing_both_the_output_and_its_rule_gets_one_edge() -> None:
    """The listed source is the stronger fact; the rule adds nothing."""
    result = _enrich(
        run_of(
            command("build:1", "custom", outputs=("gen.h",)),
            targets=[target("a::@1", "a", generated=("gen.h", "gen.h.rule"))],
        )
    )
    assert list(_edges(result, "belongs_to", "core.custom").values()) == [
        ("matched", ("command:build:1", "target:a::@1"))
    ]


def _warnings(result: Enriched) -> tuple[str, ...]:
    return next(s.warnings for s in result.plugins if s.id == "core.custom")


def test_a_command_naming_an_unknown_or_shared_target_is_warned_about() -> None:
    """No edge for either, and the warning says which."""
    result = _enrich(
        run_of(
            command("build:1", "custom", target="ghost", outputs=("x.txt",)),
            command("build:2", "custom", target="twin", outputs=("y.txt",)),
            targets=[target("t1::@1", "twin"), target("t2::@2", "twin")],
        )
    )
    assert _edges(result, "belongs_to", "core.custom") == {}
    assert _warnings(result) == (
        "build:1 names target ghost, which the run lacks",
        "target name twin belongs to several targets",
    )


def test_one_target_with_two_thousand_compiles_enriches_in_seconds() -> None:
    """Edge lookups are indexed, so the work grows with the run and not with its square."""
    count = 2000
    compiles = [
        command(f"build:{i}", "compile", target="big", source=f"s{i}.c", outputs=(f"s{i}.o",))
        for i in range(count)
    ]
    link = command("build:link", "link", start=100, target="big", outputs=("libbig.a",))
    run = run_of(*compiles, link, targets=[target("big::@1", "big", artifacts=("libbig.a",))])
    plugins = [
        CMakeStandIn(),
        core_actions.PLUGIN,
        core_files.PLUGIN,
        core_link_inputs.PLUGIN,
        core_custom.PLUGIN,
        core_tests.PLUGIN,
        core_schedule.PLUGIN,
    ]
    started = time.monotonic()
    result = enrich_run(run, plugins, store_root=Path("/nowhere"))
    elapsed = time.monotonic() - started
    assert len(_edges(result, "reads", "core.link_inputs")) == count
    assert all(s.status == "ok" for s in result.plugins)
    assert elapsed < 10, f"enrich took {elapsed:.1f} s"
