"""Step 3 of the graph: the files actions wrote and read and the artifacts of targets."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph


def add_files(graph: ExecutionGraph, actions: Sequence[ActionNode], warnings: list[str]) -> None:
    """Add the files actions wrote and read and the targets' artifacts, with their edges.

    All edges are measured: ``writes`` from an action to each output its
    commands recorded, with every such command as a fact; ``reads`` from a
    source to its compile; ``artifact_of`` from each artifact the File API
    lists to its target. A link's output and the target's artifact are one
    node. A file that two actions write gives a warning and takes the size of
    the writer that ended last. Artifacts of imported targets get no edge.
    """
    writers: dict[RootedPath, list[str]] = {}
    for action in actions:
        for output in action.outputs:
            by = tuple(
                c
                for c in action.commands
                if any(o.path == output for o in graph.command(c).outputs)
            )
            writers.setdefault(output, []).append(action.id)
            graph.add_edge(
                "writes",
                action.id,
                graph.file(output),
                origin="measured",
                reason=Reason(
                    text=f"{', '.join(by)} wrote {output.path}",
                    facts=tuple(f"command:{c}" for c in by),
                ),
            )
        if action.source is not None:
            graph.add_edge(
                "reads",
                graph.file(action.source),
                action.id,
                origin="measured",
                kind="explicit",
                reason=Reason(
                    text=f"{action.commands[0]} compiled {action.source.path}",
                    facts=(f"command:{action.commands[0]}",),
                ),
            )
    for target in graph.run.targets.nodes:
        if target.imported:
            continue
        for artifact in target.artifacts:
            graph.add_edge(
                "artifact_of",
                graph.file(artifact),
                graph.target(target.id),
                origin="measured",
                reason=Reason(
                    text=f"the File API lists {artifact.path} as an artifact of {target.name}",
                    facts=(f"target:{target.id}",),
                ),
            )
    warnings.extend(
        f"{path.root}:{path.path} is written by {', '.join(found)}"
        for path, found in writers.items()
        if len(found) > 1
    )
