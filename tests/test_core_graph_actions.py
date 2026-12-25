"""The actions step of the graph groups commands into actions with stable ids."""

from __future__ import annotations

from longpole.graphtypes import ActionNode, Edge
from longpole.run import Run
from tests.support.runs import (
    Analysed,
    analysed,
    build_file,
    command,
    core_warnings,
    links,
    run_of,
    source_file,
    target,
)
from tests.support.text import normalize


def _analyze(run: Run) -> Analysed:
    return analysed(run)


def _actions(result: Analysed) -> dict[str, ActionNode]:
    return {e.node.id: e.node for e in result.graph.nodes if isinstance(e.node, ActionNode)}


def _belongs(result: Analysed) -> tuple[Edge, ...]:
    """The ``belongs_to`` edges; the other edges are the later steps'."""
    return tuple(e.edge for e in result.graph.edges if e.edge.type == "belongs_to")


def _warnings(result: Analysed) -> tuple[str, ...]:
    return core_warnings(result.report, "graph")


LIB = target("a::@1", "a", artifacts=("liba.a",))


def test_a_compile_records_what_its_command_measured_and_belongs_to_its_target() -> None:
    """The action carries source, language and outputs; the target join is a measured edge."""
    result = _analyze(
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
    (edge,) = [e for e in result.graph.edges if e.edge.type == "belongs_to"]
    assert (edge.edge.source, edge.edge.target) == ("compile:a::@1:source:a.c", "target:a::@1")
    assert edge.edge.origin == "measured"
    assert edge.edge.reason.facts == ("command:build:1",)
    assert edge.by == "core"


def test_ar_and_ranlib_are_one_link() -> None:
    """Two link commands of a target make one action in the order they ran."""
    result = _analyze(
        run_of(
            command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
            command("build:1", "link", start=10, target="a", outputs=("liba.a",)),
            targets=[LIB],
        )
    )
    action = _actions(result)["link:a::@1"]
    assert action.commands == ("build:1", "build:2")
    assert action.outputs == (build_file("liba.a"),)
    assert len(_belongs(result)) == 1


def test_a_repeated_test_is_one_action_and_the_last_run_decides() -> None:
    """``ctest --repeat`` runs a test again; the last result is the verdict."""
    result = _analyze(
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


def test_an_action_failed_when_its_last_command_exited_non_zero() -> None:
    """The rule of ``passed``, for every kind; the core knows no cache, placement or phases."""
    result = _analyze(
        run_of(
            command("build:1", "compile", target="a", source="a.c", outputs=("a.o",), result=1),
            command("build:2", "link", start=10, target="a", outputs=("liba.a",), result=None),
            command("test:1", "test", session="test", start=0, test_name="t", result=1),
            command("test:2", "test", session="test", start=10, test_name="t", result=0),
            command("test:3", "test", session="test", start=20, test_name="u", result=2),
            targets=[LIB],
        )
    )
    actions = _actions(result)
    assert {a.id: a.outcome for a in actions.values()} == {
        "compile:a::@1:source:a.c": "failed",
        "link:a::@1": "executed",
        "test:t": "executed",
        "test:u": "failed",
    }
    assert {(a.placement, a.phases) for a in actions.values()} == {("local", ())}


def test_custom_commands_are_keyed_by_their_outputs() -> None:
    """Same outputs, in any order, are one action; no outputs means one action per command."""
    result = _analyze(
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
    assert _belongs(result) == ()


def test_wrappers_and_configure_make_no_action() -> None:
    """They stay in commands; nothing is said about them."""
    result = _analyze(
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
    only_wrapper = _analyze(
        run_of(command("install:0", "cmakeInstall", session="install", start=5, duration=30))
    )
    assert _actions(only_wrapper)["install"].commands == ("install:0",)
    both = _analyze(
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
    result = _analyze(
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
    assert _belongs(result) == ()
    [ghost] = [normalize(w) for w in _warnings(result) if "ghost" in w]
    assert "target ghost is not in the run's target graph" in ghost


def test_commands_that_cannot_be_grouped_are_named_in_warnings() -> None:
    """A compile with no source, a test with no name and an unknown role warn; the rest goes on."""
    result = _analyze(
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
    compile_, mystery, test = (normalize(w) for w in _warnings(result))
    assert "build:1: a compile without a target or source" in compile_
    assert "role 'mystery'" in mystery
    assert "test:1: a test command without a test name" in test


def test_a_name_shared_by_two_targets_ties_no_commands() -> None:
    """The snippet gives a name; with two targets of that name it cannot say which."""
    twin = target("a::@2", "a")
    result = _analyze(run_of(command("build:1", "link", target="a"), targets=[LIB, twin]))
    assert set(_actions(result)) == {"link:a"}
    assert _belongs(result) == ()
    shared = "target name a belongs to several targets"
    assert any(shared in normalize(w) for w in _warnings(result))


def test_the_same_key_in_two_sessions_is_two_actions() -> None:
    """The later session's id gets a suffix, and the graph step says so."""
    result = _analyze(
        run_of(
            command("build:1", "custom", start=0, outputs=("g.c",)),
            command("test:1", "custom", session="test", start=100, outputs=("g.c",)),
        )
    )
    assert set(_actions(result)) == {"custom:build:g.c", "custom:build:g.c@test"}
    moved = "custom:build:g.c is in sessions build and test"
    assert any(moved in normalize(w) for w in _warnings(result))


def test_targets_are_nodes_only_where_a_command_names_them() -> None:
    """A target with no command and no artifact gets no node; target links are no edges."""
    other = target("b::@1", "b")
    result = _analyze(
        run_of(
            command("build:1", "link", target="a"),
            targets=[LIB, other],
            edges=[links("a::@1", "b::@1")],
        )
    )
    assert {e.node.id for e in result.graph.nodes if e.node.type == "target"} == {"target:a::@1"}
