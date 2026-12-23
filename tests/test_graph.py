"""The rules the execution graph holds for every author, the core included."""

from __future__ import annotations

from dataclasses import replace

import pytest

from longpole.errors import PluginError
from longpole.graph import ExecutionGraph
from longpole.graphtypes import ActionNode, ActionPhase, Reason
from tests.support.runs import build_file, command, run_of

WHY = Reason(text="because", facts=("command:build:1",))


def _graph() -> tuple[ExecutionGraph, str, str]:
    """A graph with two actions, each of one command."""
    graph = ExecutionGraph(run_of(command("build:1", "custom"), command("build:2", "custom")))
    ids: list[str] = []
    for command_id in ("build:1", "build:2"):
        action = ActionNode(
            id=f"custom:#{command_id}",
            kind="custom",
            session="build",
            commands=(command_id,),
            source=None,
            language=None,
            outputs=(),
            test=None,
            config=None,
            passed=None,
        )
        graph.add_node(action)
        ids.append(action.id)
    return graph, ids[0], ids[1]


def test_a_wait_needs_a_known_cause_and_keeps_it() -> None:
    """A ``waited_for`` edge without a cause, or with one not of ``WaitCause``, is refused."""
    graph, first, second = _graph()
    with pytest.raises(PluginError, match="cause None"):
        graph.add_edge("waited_for", second, first, origin="modeled", reason=WHY)
    with pytest.raises(PluginError, match="cause 'lunch'"):
        graph.add_edge(
            "waited_for",
            second,
            first,
            origin="modeled",
            reason=WHY,
            cause="lunch",  # type: ignore[arg-type]
        )
    edge = graph.add_edge("waited_for", second, first, origin="modeled", reason=WHY, cause="order")
    assert edge.cause == "order"


def test_only_a_wait_has_a_cause() -> None:
    """Any other edge with a cause is refused."""
    graph, first, _ = _graph()
    file = graph.file(build_file("x"))
    with pytest.raises(PluginError, match="only a waited_for edge has a cause"):
        graph.add_edge("writes", first, file, origin="measured", reason=WHY, cause="data")


def test_set_action_changes_only_what_it_is_given() -> None:
    """Outcome, placement and phases each change on their own; the rest of the node stays."""
    graph, first, _ = _graph()
    before = graph.node(first)
    assert isinstance(before, ActionNode)
    graph.set_action(first, outcome="cache_hit")
    phases = (ActionPhase(name="queued", duration_ms=5), ActionPhase(name="running", duration_ms=0))
    graph.set_action(first, placement="remote", phases=phases)
    assert graph.node(first) == replace(
        before, outcome="cache_hit", placement="remote", phases=phases
    )


@pytest.mark.parametrize(
    ("element", "values", "message"),
    [
        ("custom:#nope", {"outcome": "failed"}, "not an action"),
        ("file:build:x", {"outcome": "failed"}, "not an action"),
        ("custom:#build:1", {"outcome": "skipped"}, "outcome 'skipped'"),
        ("custom:#build:1", {"placement": "cloud"}, "placement 'cloud'"),
        (
            "custom:#build:1",
            {"phases": (ActionPhase(name="waiting", duration_ms=1),)},  # type: ignore[arg-type]
            "phase 'waiting'",
        ),
        ("custom:#build:1", {"phases": (ActionPhase(name="queued", duration_ms=-1),)}, "-1 ms"),
        (
            "custom:#build:1",
            {"phases": (ActionPhase(name="queued", duration_ms=1),) * 2},
            "each name may appear once",
        ),
    ],
)
def test_a_refused_set_action_changes_nothing(
    element: str, values: dict[str, object], message: str
) -> None:
    """Every value is checked first: a good outcome next to a bad phase is not set either."""
    graph, _, _ = _graph()
    graph.file(build_file("x"))
    before = graph.nodes()
    with pytest.raises(PluginError, match=message):
        graph.set_action(element, **{"outcome": "cache_hit", **values})  # type: ignore[arg-type]
    assert graph.nodes() == before
