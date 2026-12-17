"""The ``core.tests`` plugin: where a test is defined and which target it runs.

Both come from the test listing. ``defined_in`` is measured: CMake records the
``add_test`` call. A test belongs to a target, and reads its file, when its
program is the artifact of a target; that is a match, not a measurement. A
test that runs a script or a system tool gets neither edge. Command lines are
not looked at: ``program`` is what the listing says ``argv[0]`` is.
"""

from __future__ import annotations

from longpole import __version__
from longpole.enriched import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, EnrichContext
from longpole.run import TestDefinition

ID = "core.tests"


class CoreTests:
    """Plugin that adds ``defined_in``, ``belongs_to`` and ``reads`` edges for test actions.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ("core.actions",)

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Tie each test action to its ``add_test`` line and to the target whose program it runs."""
        definitions: dict[str, TestDefinition] = {}
        for definition in ctx.run.tests:
            definitions.setdefault(definition.name, definition)
        owners: dict[RootedPath, list[str]] = {}
        for node in ctx.run.targets.nodes:
            if not node.imported:
                for artifact in node.artifacts:
                    owners.setdefault(artifact, []).append(node.id)
        warnings: list[str] = []
        for action in ctx.nodes("action"):
            if not isinstance(action, ActionNode) or action.kind != "test" or action.test is None:
                continue
            definition = definitions.get(action.test)
            if definition is None:
                warnings.append(f"test {action.test} ran but is not in the test listing")
                continue
            fact = f"test:{definition.name}"
            if definition.defined_at:
                frame = definition.defined_at[0]
                ctx.add_edge(
                    "defined_in",
                    action.id,
                    ctx.file(frame.file),
                    origin="measured",
                    reason=Reason(
                        text=f"the test listing puts add_test at {frame.file.path}:{frame.line}",
                        facts=(fact,),
                        at=(frame,),
                    ),
                )
            program = definition.program
            if program is None or program not in owners:
                continue
            ctx.add_edge(
                "reads",
                ctx.file(program),
                action.id,
                origin="matched",
                reason=Reason(
                    text=f"test {definition.name} runs {program.path}",
                    facts=(fact,),
                    at=definition.defined_at[:1],
                ),
            )
            for fid in owners[program]:
                ctx.add_edge(
                    "belongs_to",
                    action.id,
                    ctx.target(fid),
                    origin="matched",
                    reason=Reason(
                        text=f"test {definition.name} runs {program.path}, an artifact of {fid}",
                        facts=(fact, f"target:{fid}"),
                        at=definition.defined_at[:1],
                    ),
                )
        return tuple(warnings)


PLUGIN = CoreTests()
"""The core.tests plugin."""
