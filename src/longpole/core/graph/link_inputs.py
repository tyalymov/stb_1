"""Step 4 of the graph: the objects each link read."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from longpole.graphtypes import ActionNode, Reason

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph


def add_link_inputs(
    graph: ExecutionGraph, actions: Sequence[ActionNode], targets: dict[str, str]
) -> None:
    """Add a matched ``reads`` edge from each object a target compiled to the target's link.

    A link's snippet does not record what it read, so the inputs are matched:
    every output of a compile of the same target, as ``targets`` ties them.
    Libraries of other targets get no edge; the schedule orders the link
    after them from the File API's target dependencies. Objects of an
    ``OBJECT`` library are not found yet.

    Args:
        graph: The graph being built.
        actions: The actions of step 1.
        targets: File API id of the target of a compile or a link, by action id.
    """
    compiles: dict[str, list[ActionNode]] = {}
    for action in actions:
        if action.kind == "compile" and action.id in targets:
            compiles.setdefault(targets[action.id], []).append(action)
    for link in actions:
        if link.kind != "link" or link.id not in targets:
            continue
        linked: set[str] = set()
        for compile_ in compiles.get(targets[link.id], []):
            for output in compile_.outputs:
                file_id = graph.file(output)
                if file_id in linked:
                    continue
                linked.add(file_id)
                graph.add_edge(
                    "reads",
                    file_id,
                    link.id,
                    origin="matched",
                    reason=Reason(
                        text=f"{link.id} links the objects its target's compiles wrote",
                        facts=(
                            f"command:{compile_.commands[0]}",
                            f"command:{link.commands[0]}",
                        ),
                    ),
                )
