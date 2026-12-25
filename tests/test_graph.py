"""The rules the execution graph holds for every author, the core included."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import get_args

import pytest

from longpole.errors import PluginError
from longpole.graph import ExecutionGraph
from longpole.graphtypes import (
    EDGE_ENDS,
    NODE_TYPES,
    ActionNode,
    ActionPhase,
    Edge,
    FileNode,
    Node,
    Reason,
    ResourceNode,
    resource_id,
)
from tests.support.runs import build_file, command, run_of, target

WHY = Reason(text="because", facts=("command:build:1",))


def _action(command_id: str) -> ActionNode:
    """A custom action of one command, with the model's defaults."""
    return ActionNode(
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


def _graph() -> tuple[ExecutionGraph, str, str]:
    """A graph with two actions, each of one command; the run also has the target ``a::@1``."""
    graph = ExecutionGraph(
        run_of(
            command("build:1", "custom"),
            command("build:2", "custom"),
            command("build:3", "custom"),
            targets=[target("a::@1", "a")],
        )
    )
    first, second = _action("build:1"), _action("build:2")
    graph.add_node(first)
    graph.add_node(second)
    return graph, first.id, second.id


def _one_of_each(graph: ExecutionGraph, action: str) -> dict[str, str]:
    """Ids of one node of each core type that can end an edge, by type."""
    pool = resource_id("pool")
    graph.add_node(ResourceNode(id=pool))
    return {
        "action": action,
        "file": graph.file(build_file("x")),
        "target": graph.target("a::@1"),
        "resource": pool,
    }


def _wrong_ends() -> list[tuple[str, str, str]]:
    """Per core edge type: a source type it refuses with a good target, and the other way round."""
    types = ("action", "file", "target", "resource")
    cases: list[tuple[str, str, str]] = []
    for type_, (sources, targets) in EDGE_ENDS.items():
        cases.append((type_, next(t for t in types if t not in sources), min(targets)))
        cases.append((type_, min(sources), next(t for t in types if t not in targets)))
    return cases


def test_the_node_types_are_those_of_the_node_classes() -> None:
    """``NODE_TYPES`` is written out by hand, so it must follow the node classes."""
    assert {node.type for node in get_args(Node)} == NODE_TYPES


@pytest.mark.parametrize(("type_", "source", "target_"), _wrong_ends())
def test_a_core_edge_refuses_an_end_of_a_type_it_does_not_allow(
    type_: str, source: str, target_: str
) -> None:
    """Every row of ``EDGE_ENDS`` is enforced at both ends; ``uses`` from a file is one case."""
    graph, first, _ = _graph()
    ids = _one_of_each(graph, first)
    with pytest.raises(PluginError, match=f"a {type_} edge goes from"):
        graph.add_edge(
            type_,
            ids[source],
            ids[target_],
            origin="modeled",
            reason=WHY,
            kind="explicit" if type_ == "reads" else None,
            cause="order" if type_ == "waited_for" else None,
        )
    assert graph.edges() == ()


@pytest.mark.parametrize("source", ["action", "target"])
def test_defined_in_goes_from_an_action_or_a_target_to_a_file(source: str) -> None:
    """The one core edge type with two source types takes both."""
    graph, first, _ = _graph()
    ids = _one_of_each(graph, first)
    edge = graph.add_edge("defined_in", ids[source], ids["file"], origin="matched", reason=WHY)
    assert graph.edges("defined_in") == (edge,)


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


def test_set_action_keeps_what_it_is_not_given() -> None:
    """Setting only the outcome leaves placement and phases as an earlier call set them."""
    graph, first, _ = _graph()
    phases = (ActionPhase(name="queued", duration_ms=5),)
    graph.set_action(first, placement="remote", phases=phases)
    graph.set_action(first, outcome="failed")
    node = graph.node(first)
    assert isinstance(node, ActionNode)
    assert (node.outcome, node.placement, node.phases) == ("failed", "remote", phases)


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
        ("custom:#build:1", {"phases": (ActionPhase(name="queued", duration_ms=True),)}, "True ms"),
        (
            "custom:#build:1",
            {"phases": (ActionPhase(name="queued", duration_ms=1),) * 2},
            "each name may appear once",
        ),
        ("custom:#build:1", {"phases": ("queued",)}, "it is an ActionPhase"),
        (
            "custom:#build:1",
            {"phases": [ActionPhase(name="queued", duration_ms=1)]},
            r"phases \[.*\]; they are a tuple",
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


def test_an_action_uses_a_resource() -> None:
    """A resource is a node of its own type; ``uses`` goes from an action to it, not to a file."""
    graph, first, _ = _graph()
    pool = resource_id("link_pool")
    graph.add_node(ResourceNode(id=pool, capacity=2))
    edge = graph.add_edge("uses", first, pool, origin="measured", reason=WHY)
    assert (graph.node(pool), graph.edges("uses")) == (ResourceNode(id=pool, capacity=2), (edge,))
    file = graph.file(build_file("x"))
    with pytest.raises(PluginError, match="a uses edge goes from action to resource"):
        graph.add_edge("uses", first, file, origin="measured", reason=WHY)


@pytest.mark.parametrize(
    ("node", "message"),
    [
        (ResourceNode(id="pool:link"), "'resource:<name>'"),
        (ResourceNode(id="resource:"), "'resource:<name>'"),
        (ResourceNode(id="resource:link", capacity=0), "capacity 0"),
        (ResourceNode(id="resource:link", capacity=True), "capacity True"),
        (ResourceNode(id="resource:link", capacity=1.5), "capacity 1.5"),  # type: ignore[arg-type]
    ],
)
def test_a_resource_needs_a_name_and_a_whole_capacity_of_at_least_one(
    node: ResourceNode, message: str
) -> None:
    """Zero would let no action start; ``True`` and ``1.5`` are not counts of actions."""
    graph, _, _ = _graph()
    with pytest.raises(PluginError, match=message):
        graph.add_node(node)
    assert graph.node(node.id) is None


def test_a_resource_of_unknown_capacity_is_accepted() -> None:
    """The default capacity ``None`` says nobody knows it."""
    graph, _, _ = _graph()
    pool = ResourceNode(id=resource_id("pool"))
    graph.add_node(pool)
    assert graph.node(pool.id) == pool


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"outcome": "skipped"}, "outcome 'skipped'"),
        ({"placement": "moon"}, "placement 'moon'"),
        ({"phases": (ActionPhase(name="queued", duration_ms=-1),)}, "-1 ms"),
        ({"phases": (ActionPhase(name="queued", duration_ms=1),) * 2}, "each name may appear once"),
        ({"phases": ("queued",)}, "it is an ActionPhase"),
        ({"phases": None}, "phases None; they are a tuple"),
        ({"note": 3}, "the note 3"),
    ],
)
def test_add_node_holds_an_action_to_the_rules_of_set_action(
    changes: dict[str, object], message: str
) -> None:
    """An action cannot come in with what :meth:`ExecutionGraph.set_action` would refuse."""
    graph, _, _ = _graph()
    action = replace(_action("build:3"), **changes)  # type: ignore[arg-type]
    with pytest.raises(PluginError, match=message):
        graph.add_node(action)
    assert graph.node(action.id) is None


def test_a_resource_needs_a_text_note() -> None:
    """A resource with a note that is not text is refused like an action."""
    graph, _, _ = _graph()
    node = ResourceNode(id=resource_id("pool"), note=1)  # type: ignore[arg-type]
    with pytest.raises(PluginError, match="the note 1; a note is text or None"):
        graph.add_node(node, by="acme")
    assert graph.node(node.id) is None


def test_only_actions_and_resources_with_text_ids_are_added_as_nodes() -> None:
    """Files and targets come from file() and target(); other nodes and non-text ids are refused."""
    graph, _, _ = _graph()
    file = FileNode(id="file:build:x", path=build_file("x"), size=None, generated=False)
    for node in (file, "resource:pool", ResourceNode(id=5)):  # type: ignore[arg-type]
        with pytest.raises(PluginError):
            graph.add_node(node, by="acme")  # type: ignore[arg-type]
    assert graph.node("file:build:x") is None


def test_an_edge_of_a_type_outside_the_model_is_refused() -> None:
    """A plugin has no edge types of its own, prefixed with its id or not."""
    graph, first, second = _graph()
    for type_ in ("acme.depends", "depends", "action"):
        with pytest.raises(PluginError, match=re.escape(f"edge of type {type_!r}")):
            graph.add_edge(type_, first, second, origin="modeled", reason=WHY, by="acme")
    assert graph.edges() == ()


def test_a_note_or_ext_on_an_element_that_cannot_be_a_key_is_refused() -> None:
    """A plugin's call is not type-checked; an unhashable element is a refusal, not a TypeError."""
    graph, _, _ = _graph()
    with pytest.raises(PluginError, match=r"node \['x'\], which does not exist"):
        graph.set_note(["x"], "n", by="acme")  # type: ignore[arg-type]
    with pytest.raises(PluginError, match=r"node \{'x': 1\}, which does not exist"):
        graph.set_ext({"x": 1}, {}, by="acme")  # type: ignore[arg-type]


def test_a_note_goes_on_any_node_or_edge_and_changes_nothing_else() -> None:
    """The note replaces the stored node or edge; ``None`` clears it; ext stays."""
    graph, first, second = _graph()
    file = graph.file(build_file("x"))
    edge = graph.add_edge("writes", first, file, origin="measured", reason=WHY)
    graph.set_ext(first, {"n": 1}, by="acme")
    graph.set_note(first, "ran twice")
    graph.set_note(file, "a stamp")
    graph.set_note(edge, "the stamp of the run")
    graph.set_note(file, None)
    assert [(n.id, n.note) for n in graph.nodes()] == [
        (first, "ran twice"),
        (second, None),
        (file, None),
    ]
    assert graph.edges("writes") == (replace(edge, note="the stamp of the run"),)
    assert graph.ext(first) == {"acme": {"n": 1}}


def test_an_edge_note_is_cleared_with_none() -> None:
    """The edge is stored as it was added."""
    graph, first, _ = _graph()
    edge = graph.add_edge(
        "writes", first, graph.file(build_file("x")), origin="measured", reason=WHY
    )
    graph.set_note(edge, "a stamp")
    graph.set_note(edge, None)
    assert graph.edges("writes") == (edge,)


def test_a_note_that_is_not_text_is_refused() -> None:
    """The node keeps its note."""
    graph, first, _ = _graph()
    with pytest.raises(PluginError, match="the note 3"):
        graph.set_note(first, 3)  # type: ignore[arg-type]
    node = graph.node(first)
    assert node is not None and node.note is None


def test_a_note_or_ext_on_something_missing_is_refused() -> None:
    """A node id or an edge the graph does not have is a bad call, for either setter."""
    graph, first, second = _graph()
    stray = graph.add_edge("waited_for", second, first, origin="modeled", reason=WHY, cause="order")
    missing_edge: Edge = replace(stray, source=first, target=second)
    gone = re.escape(f"edge waited_for {first} -> {second}, which does not exist")
    with pytest.raises(PluginError, match="node 'custom:#nope', which does not exist"):
        graph.set_note("custom:#nope", "x")
    with pytest.raises(PluginError, match=gone):
        graph.set_note(missing_edge, "x")
    with pytest.raises(PluginError, match="node 'custom:#nope', which does not exist"):
        graph.set_ext("custom:#nope", {}, by="acme")
    with pytest.raises(PluginError, match=gone):
        graph.set_ext(missing_edge, {}, by="acme")


def _state(graph: ExecutionGraph) -> tuple[object, ...]:
    """Everything a reader sees of a graph: nodes, edges, and the author and ext of each."""
    elements: list[str | Edge] = [*(node.id for node in graph.nodes()), *graph.edges()]
    return (
        graph.nodes(),
        graph.edges(),
        [(graph.author(element), graph.ext(element)) for element in elements],
    )


def test_a_copy_has_the_same_nodes_edges_authors_and_ext() -> None:
    """In the same order, over the same run."""
    graph, first, second = _graph()
    edge = graph.add_edge("waited_for", second, first, origin="modeled", reason=WHY, cause="order")
    graph.file(build_file("x"), by="acme")
    graph.set_ext(edge, {"n": [1]}, by="acme")
    staged = graph.copy()
    assert staged.run is graph.run
    assert _state(staged) == _state(graph)


def test_writes_to_a_copy_leave_the_original_as_it_was() -> None:
    """Every kind of write, ext of the core's and a plugin's elements included."""
    graph, first, second = _graph()
    edge = graph.add_edge("waited_for", second, first, origin="modeled", reason=WHY, cause="order")
    graph.set_ext(first, {"n": [1]}, by="acme")
    before = _state(graph)

    staged = graph.copy()
    file = staged.file(build_file("x"), by="acme")
    staged.add_edge("writes", first, file, origin="measured", reason=WHY, by="acme")
    staged.add_node(_action("build:3"), by="acme")
    staged.set_action(first, outcome="cache_hit", by="acme")
    staged.set_note(edge, "late", by="acme")
    staged.set_ext(first, {"n": [2]}, by="acme")
    staged.set_ext(first, {"seen": True}, by="other")
    staged.set_ext(edge, {"seen": True}, by="other")

    assert _state(graph) == before
    assert _state(staged) != before
