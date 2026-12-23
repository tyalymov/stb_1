"""The rules the execution graph holds for every author, the core included."""

from __future__ import annotations

import pytest

from longpole.errors import PluginError
from longpole.graph import ExecutionGraph
from longpole.graphtypes import ActionNode, Reason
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
