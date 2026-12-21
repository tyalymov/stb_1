"""A plugin may put a node of its own on a core edge; the core plugins look past it."""

from __future__ import annotations

from typing import cast

from longpole.graphtypes import ActionNode, PluginNode, Reason
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, AnalyzeContext
from tests.support.reports import sample_run
from tests.support.runs import analysed

UNIT = "acme.pch.unit:all"


class Pch:
    """A plugin that ties every action and target to one node of its own with core edges.

    Each action ``reads`` the node and ``belongs_to`` it, and the node
    ``belongs_to`` each target: a precompiled header that every compile uses
    would look like this.
    """

    id = "acme.pch"
    version = "1"
    api_version = 1
    reads: tuple[str, ...] = ("action",)
    # Reading ``target`` would be a cycle with core.tests, which reads ``belongs_to``.
    writes: tuple[str, ...] = ("acme.pch.unit", "target", "reads", "belongs_to")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add the node and the edges."""
        ctx.add_node(PluginNode(id=UNIT, type="acme.pch.unit"))
        for action in ctx.nodes("action"):
            assert isinstance(action, ActionNode)
            why = Reason(
                text="every action uses the unit", facts=(f"command:{action.commands[0]}",)
            )
            ctx.add_edge("reads", UNIT, action.id, origin="modeled", reason=why)
            ctx.add_edge("belongs_to", action.id, UNIT, origin="modeled", reason=why)
        for target in ctx.run.targets.nodes:
            why = Reason(text="the unit is built for every target", facts=(f"target:{target.id}",))
            ctx.add_edge("belongs_to", UNIT, ctx.target(target.id), origin="modeled", reason=why)
        return ()


def test_core_plugins_give_the_same_graph_and_report_with_a_plugin_node_on_core_edges() -> None:
    """Every core plugin stays ``ok``; its sections and edges are those of a run without ``Pch``.

    The core plugins skip an edge end that is not of the type the edge has in
    ``docs/graph.md``. The unit is read by every action but written by none,
    so ``core.schedule`` adds no wait for it, and a custom command that
    belongs only to the unit still belongs to no target.
    """
    core = engine.select("core.*", ANALYZE)
    alone = analysed(sample_run(), *core)
    shared = analysed(sample_run(), *core, Pch())

    assert {s.id: s.status for s in shared.report.plugins} == {
        **{s.id: "ok" for s in alone.report.plugins},
        "acme.pch": "ok",
    }
    assert shared.report.sections == alone.report.sections
    assert [e for e in shared.graph.edges if e.by != "acme.pch"] == list(alone.graph.edges)
    critical_path = cast("dict[str, object]", alone.report.sections["core.critical_path"].data)
    assert critical_path["unattributed"] != [], "the custom command of the run has no target"
