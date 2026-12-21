"""The ``core.files`` plugin: which action wrote or read which file, and whose artifact it is.

Everything here is measured: an action's outputs are what its commands
recorded as written, a compile's source is what its snippet names, and a
target's artifacts are what the File API lists. A link's output and the
target's artifact are one node, because both name the same rooted path.
"""

from __future__ import annotations

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.run import Command

ID = "core.files"


class CoreFiles:
    """Plugin that adds the file nodes and the edges between files, actions and targets.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        reads: Data types the plugin reads.
        writes: Data types the plugin writes.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ("action",)
    writes: tuple[str, ...] = ("file", "target", "writes", "reads", "artifact_of")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add ``writes``, ``reads`` and ``artifact_of`` edges; warn on a file with two writers."""
        writers: dict[RootedPath, list[str]] = {}
        commands = {command.id: command for command in ctx.run.commands}
        for action in ctx.nodes("action"):
            if not isinstance(action, ActionNode):
                continue
            _add_writes(ctx, action, commands, writers)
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
        return tuple(
            f"{path.root}:{path.path} is written by {', '.join(actions)}"
            for path, actions in writers.items()
            if len(actions) > 1
        )


def _add_writes(
    ctx: AnalyzeContext,
    action: ActionNode,
    commands: dict[str, Command],
    writers: dict[RootedPath, list[str]],
) -> None:
    """One ``writes`` edge per output of the action, with the commands that wrote it as facts."""
    for output in action.outputs:
        by = tuple(
            cid for cid in action.commands if any(o.path == output for o in commands[cid].outputs)
        )
        writers.setdefault(output, []).append(action.id)
        ctx.add_edge(
            "writes",
            action.id,
            ctx.file(output),
            origin="measured",
            reason=Reason(
                text=f"{', '.join(by)} wrote {output.path}",
                facts=tuple(f"command:{cid}" for cid in by),
            ),
        )


PLUGIN = CoreFiles()
"""The core.files plugin."""
