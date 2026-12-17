"""``core.actions`` groups commands into actions with stable ids."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from longpole.enrich import enrich_run
from longpole.enriched import ActionNode, Enriched
from longpole.model import PluginStatus
from longpole.plugins.core_actions import PLUGIN
from longpole.run import Run
from tests.support.runs import build_file, command, links, run_of, source_file, target


@dataclass
class _CMake:
    """Stands in for ``core.cmake``, which ``core.actions`` requires; it has no enrich hook."""

    id: str = "core.cmake"
    requires: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1


def _enrich(run: Run) -> Enriched:
    return enrich_run(run, [_CMake(), PLUGIN], store_root=Path("/nowhere"))


def _actions(result: Enriched) -> dict[str, ActionNode]:
    return {e.node.id: e.node for e in result.graph.nodes if isinstance(e.node, ActionNode)}


def _warnings(result: Enriched) -> tuple[str, ...]:
    return next(s.warnings for s in result.plugins if s.id == "core.actions")


LIB = target("a::@1", "a", artifacts=("liba.a",))


def test_a_compile_records_what_its_command_measured_and_belongs_to_its_target() -> None:
    """The action carries source, language and outputs; the target join is a measured edge."""
    result = _enrich(
        run_of(
            command(
                "build:1",
                "compile",
                target="a",
                source="a.c",
                outputs=("a.o",),
                language="C",
                config="Debug",
            ),
            targets=[LIB],
        )
    )
    action = _actions(result)["compile:a::@1:source:a.c"]
    assert (action.kind, action.session, action.commands) == ("compile", "build", ("build:1",))
    assert action.source == source_file("a.c")
    assert (action.language, action.config, action.outputs) == ("C", "Debug", (build_file("a.o"),))
    (edge,) = result.graph.edges
    assert (edge.edge.type, edge.edge.source, edge.edge.target) == (
        "belongs_to",
        "compile:a::@1:source:a.c",
        "target:a::@1",
    )
    assert edge.edge.origin == "measured"
    assert edge.edge.reason.facts == ("command:build:1",)
    assert edge.by == "core.actions"


def test_ar_and_ranlib_are_one_link() -> None:
    """Two link commands of a target make one action in the order they ran."""
    result = _enrich(
        run_of(
            command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
            command("build:1", "link", start=10, target="a", outputs=("liba.a",)),
            targets=[LIB],
        )
    )
    action = _actions(result)["link:a::@1"]
    assert action.commands == ("build:1", "build:2")
    assert action.outputs == (build_file("liba.a"),)
    assert len(result.graph.edges) == 1


def test_a_repeated_test_is_one_action_and_the_last_run_decides() -> None:
    """``ctest --repeat`` runs a test again; the last result is the verdict."""
    result = _enrich(
        run_of(
            command("test:1", "test", session="test", start=0, test_name="t", result=1),
            command("test:2", "test", session="test", start=10, test_name="t", result=0),
            command("test:3", "test", session="test", start=20, test_name="u", result=1),
            command("test:4", "test", session="test", start=30, test_name="v", result=None),
        )
    )
    actions = _actions(result)
    assert actions["test:t"].commands == ("test:1", "test:2")
    assert (actions["test:t"].passed, actions["test:u"].passed, actions["test:v"].passed) == (
        True,
        False,
        None,
    )
    assert actions["test:t"].test == "t"
    assert actions["test:t"].session == "test"


def test_custom_commands_are_keyed_by_their_outputs() -> None:
    """Same outputs, in any order, are one action; no outputs means one action per command."""
    result = _enrich(
        run_of(
            command("build:1", "custom", start=0, outputs=("g.c", "g.h")),
            command("build:2", "custom", start=5, outputs=("g.h", "g.c")),
            command("build:3", "custom", start=6, outputs=("other.c",)),
            command("build:4", "custom", start=7),
            command("build:5", "custom", start=8),
        )
    )
    actions = _actions(result)
    assert set(actions) == {
        "custom:build:g.c,build:g.h",
        "custom:build:other.c",
        "custom:#build:4",
        "custom:#build:5",
    }
    assert actions["custom:build:g.c,build:g.h"].commands == ("build:1", "build:2")
    assert result.graph.edges == ()


def test_wrappers_and_configure_make_no_action() -> None:
    """They stay in commands; nothing is said about them."""
    result = _enrich(
        run_of(
            command("configure:0", "configure", session="configure"),
            command("configure:1", "generate", session="configure"),
            command("build:0", "build"),
            command("build:1", "cmakeBuild"),
            command("test:0", "ctest", session="test"),
        )
    )
    assert result.graph.nodes == ()
    assert _warnings(result) == ()


def test_install_is_one_action_and_a_wrapper_stands_in_only_without_script_commands() -> None:
    """Per-script ``install`` commands win; ``cmakeInstall`` is the fallback."""
    only_wrapper = _enrich(
        run_of(command("install:0", "cmakeInstall", session="install", start=5, duration=30))
    )
    assert _actions(only_wrapper)["install"].commands == ("install:0",)
    both = _enrich(
        run_of(
            command("install:0", "cmakeInstall", session="install", start=0, duration=40),
            command("install:1", "install", session="install", start=5),
            command("install:2", "install", session="install", start=10),
        )
    )
    assert _actions(both)["install"].commands == ("install:1", "install:2")
    assert _actions(both)["install"].kind == "install"
    assert _actions(both)["install"].outputs == ()


def test_a_target_the_run_does_not_know_falls_back_to_its_name_with_a_warning() -> None:
    """Without a target graph the ids still exist, and nothing is claimed about a target."""
    result = _enrich(
        run_of(
            command("build:1", "compile", target="ghost", source="g.c"),
            command("build:2", "compile", target="ghost", source="h.c"),
            command("build:3", "link", target="ghost"),
        )
    )
    assert set(_actions(result)) == {
        "compile:ghost:source:g.c",
        "compile:ghost:source:h.c",
        "link:ghost",
    }
    assert result.graph.edges == ()
    assert [w for w in _warnings(result) if "ghost" in w] == [
        "target ghost is not in the run's target graph; ids use its name"
    ]


def test_commands_that_cannot_be_grouped_are_named_in_warnings() -> None:
    """A compile with no source, a test with no name and an unknown role warn; the rest goes on."""
    result = _enrich(
        run_of(
            command("build:1", "compile", target="a"),
            command("test:1", "test", session="test"),
            command("build:2", "mystery"),
            command("build:3", "mystery"),
            command("build:4", "link", target="a"),
            targets=[LIB],
        )
    )
    assert set(_actions(result)) == {"link:a::@1"}
    assert _warnings(result) == (
        "build:1: a compile without a target or source; no action",
        "commands with role 'mystery' make no action",
        "test:1: a test command without a test name; no action",
    )


def test_a_name_shared_by_two_targets_ties_no_commands() -> None:
    """The snippet gives a name; with two targets of that name it cannot say which."""
    twin = target("a::@2", "a")
    result = _enrich(run_of(command("build:1", "link", target="a"), targets=[LIB, twin]))
    assert set(_actions(result)) == {"link:a"}
    assert result.graph.edges == ()
    assert any("belongs to several targets" in w for w in _warnings(result))


def test_the_same_key_in_two_sessions_is_two_actions() -> None:
    """The later session's id gets a suffix, and the plugin says so."""
    result = _enrich(
        run_of(
            command("build:1", "custom", start=0, outputs=("g.c",)),
            command("test:1", "custom", session="test", start=100, outputs=("g.c",)),
        )
    )
    assert set(_actions(result)) == {"custom:build:g.c", "custom:build:g.c@test"}
    assert any("sessions build and test" in w for w in _warnings(result))


def test_the_plugin_is_skipped_when_core_cmake_failed() -> None:
    """It needs the commands core.cmake hands over."""
    failed = PluginStatus(id="core.cmake", version="0", status="failed", elapsed_ms=1, message="x")
    result = _enrich(run_of(command("build:1", "link", target="a"), plugins=[failed]))
    (status,) = result.plugins
    assert status.status == "skipped"
    assert result.graph.nodes == ()


def test_targets_are_nodes_only_where_a_command_names_them() -> None:
    """An unused target gets no node; links between targets are another plugin's."""
    other = target("b::@1", "b")
    result = _enrich(
        run_of(
            command("build:1", "link", target="a"),
            targets=[LIB, other],
            edges=[links("a::@1", "b::@1")],
        )
    )
    assert {e.node.id for e in result.graph.nodes} == {"link:a::@1", "target:a::@1"}
