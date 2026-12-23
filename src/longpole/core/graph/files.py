"""Step 3 of the graph: the files actions wrote and read and the artifacts of targets."""

from __future__ import annotations

from collections.abc import Sequence

from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import AnalyzeContext


def add_files(ctx: AnalyzeContext, actions: Sequence[ActionNode], warnings: list[str]) -> None:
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
                c for c in action.commands if any(o.path == output for o in ctx.command(c).outputs)
            )
            writers.setdefault(output, []).append(action.id)
            ctx.add_edge(
                "writes",
                action.id,
                ctx.file(output),
                origin="measured",
                reason=Reason(
                    text=f"{', '.join(by)} wrote {output.path}",
                    facts=tuple(f"command:{c}" for c in by),
                ),
            )
        if action.source is not None:
            ctx.add_edge(
                "reads",
                ctx.file(action.source),
                action.id,
                origin="measured",
                reason=Reason(
                    text=f"{action.commands[0]} compiled {action.source.path}",
                    facts=(f"command:{action.commands[0]}",),
                ),
            )
    for target in ctx.run.targets.nodes:
        if target.imported:
            continue
        for artifact in target.artifacts:
            ctx.add_edge(
                "artifact_of",
                ctx.file(artifact),
                ctx.target(target.id),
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
