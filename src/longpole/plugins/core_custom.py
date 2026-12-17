"""The ``core.custom`` plugin: which target a custom command belongs to.

Two ways, strongest first. Measured: the instrumentation snippet of a
``PRE_BUILD``, ``PRE_LINK`` or ``POST_BUILD`` command names its target. Matched:
a command that produces a file a target lists as a generated source belongs to
every target that lists it. A command that neither names a target nor makes a
listed source gets no edge.
"""

from __future__ import annotations

from longpole import __version__
from longpole.enriched import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, EnrichContext

ID = "core.custom"


class CoreCustom:
    """Plugin that adds ``belongs_to`` edges from custom actions to targets.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ("core.files",)

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Add ``belongs_to`` for each custom action, measured when it can be, else matched."""
        by_name: dict[str, list[str]] = {}
        listed: dict[RootedPath, list[str]] = {}
        for target in ctx.run.targets.nodes:
            if target.imported:
                continue
            by_name.setdefault(target.name, []).append(target.id)
            for source in target.sources:
                if source.generated:
                    listed.setdefault(source.path, []).append(target.id)
        commands = {command.id: command for command in ctx.run.commands}
        for action in ctx.nodes("action"):
            if not isinstance(action, ActionNode) or action.kind != "custom":
                continue
            named = next(
                (commands[c] for c in action.commands if commands[c].target is not None), None
            )
            if named is not None and named.target is not None:
                ids = by_name.get(named.target, [])
                if len(ids) == 1:
                    ctx.add_edge(
                        "belongs_to",
                        action.id,
                        ctx.target(ids[0]),
                        origin="measured",
                        reason=Reason(
                            text=f"{named.id} names target {named.target}",
                            facts=(f"command:{named.id}",),
                        ),
                    )
                continue
            matched = dict.fromkeys(
                fid for output in action.outputs for fid in listed.get(output, [])
            )
            for fid in matched:
                ctx.add_edge(
                    "belongs_to",
                    action.id,
                    ctx.target(fid),
                    origin="matched",
                    reason=Reason(
                        text=f"{action.id} makes a generated source of target {fid}",
                        facts=(f"command:{action.commands[0]}", f"target:{fid}"),
                    ),
                )
        return ()


PLUGIN = CoreCustom()
"""The core.custom plugin."""
