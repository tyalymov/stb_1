"""The ``core.custom`` plugin: which target a custom command belongs to.

``core.actions`` ties a compile or a link to its target because the snippet of
the command names the target. The snippet of an ``add_custom_command(OUTPUT ...)``
names none, so its ``custom`` action has no target. The plugins that count time
per target or schedule a target's commands need one. This plugin reads the
``custom`` actions, the commands of ``ctx.run`` and the targets of the File API,
and writes a ``belongs_to`` edge from a custom action to each of its targets.

Example: the project of :mod:`longpole.plugins.core_actions` with a custom
command that generates version.h, which main.c includes. The parts that matter
here:

    src/CMakeLists.txt
        add_custom_command(OUTPUT version.h
          COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/version.h.in version.h
          DEPENDS version.h.in)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)

Before the plugin, the custom action has no edge. Its one command names no
target, and the File API lists version.h as a generated source of app, together
with ``version.h.rule``. ``@6890...`` is the File API id of the ``src`` directory,
shortened:

    custom:build:version.h
    |   outputs build:version.h
    `-- build:6  cmake -E copy .../version.h.in version.h  (target: none)

    target app::@6890...   sources: source:main.c,
                                    build:version.h (generated),
                                    build:version.h.rule (generated)
    target util::@6890...  sources: source:util.c

After it, one matched edge:

    custom:build:version.h  --belongs_to-->  target:app::@6890...
        matched: "custom:build:version.h makes a generated source of target app::@6890..."
        facts: command:build:6, target:app::@6890...

app also lists ``version.h.rule``, which gives the same target, so no second
edge is added. util does not list version.h and gets no edge.

The rules behind it:

* Measured first. The snippet of a ``PRE_BUILD``, ``PRE_LINK`` or ``POST_BUILD``
  command names its target. That gives one measured edge, and nothing is matched
  for that action. A name that the run lacks, or that several targets share,
  gives a warning and no edge.
* Matched from generated sources. A command that produces a file a target lists
  as a generated source belongs to every target that lists it.
* Matched from ``.rule`` files. A command whose output ``<path>`` has
  ``<path>.rule`` among a target's sources belongs to that target too. CMake
  lists the ``.rule`` file next to the output, as for app above. For a custom
  target that has the output in ``DEPENDS`` and lists no source for the output
  itself, the ``.rule`` file is the only trace. A target that already has an
  edge from its generated source gets no second one.
* Imported targets are skipped. A command that neither names a target nor makes
  a listed source gets no edge.
"""

from __future__ import annotations

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext

ID = "core.custom"

_RULE = ".rule"
"""Suffix of the file CMake lists as a source for the output of a custom command."""


class CoreCustom:
    """Plugin that adds ``belongs_to`` edges from custom actions to targets.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ("action",)
    writes: tuple[str, ...] = ("target", "belongs_to")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add ``belongs_to`` for each custom action, measured when it can be, else matched."""
        by_name: dict[str, list[str]] = {}
        listed: dict[RootedPath, list[str]] = {}
        ruled: dict[RootedPath, list[str]] = {}
        for target in ctx.run.targets.nodes:
            if target.imported:
                continue
            by_name.setdefault(target.name, []).append(target.id)
            for source in target.sources:
                if source.generated:
                    listed.setdefault(source.path, []).append(target.id)
                if source.path.path.endswith(_RULE):
                    output = RootedPath(root=source.path.root, path=source.path.path[: -len(_RULE)])
                    ruled.setdefault(output, []).append(target.id)
        warnings: dict[str, None] = {}
        commands = {command.id: command for command in ctx.run.commands}
        for action in ctx.nodes("action"):
            if not isinstance(action, ActionNode) or action.kind != "custom":
                continue
            named = next(
                (commands[c] for c in action.commands if commands[c].target is not None), None
            )
            if named is not None and named.target is not None:
                ids = by_name.get(named.target, [])
                if not ids:
                    warnings[f"{named.id} names target {named.target}, which the run lacks"] = None
                elif len(ids) > 1:
                    warnings[f"target name {named.target} belongs to several targets"] = None
                else:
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
            by_rule: dict[str, RootedPath] = {}
            for output in action.outputs:
                for fid in ruled.get(output, []):
                    if fid not in matched:
                        by_rule.setdefault(fid, output)
            for fid, output in by_rule.items():
                ctx.add_edge(
                    "belongs_to",
                    action.id,
                    ctx.target(fid),
                    origin="matched",
                    reason=Reason(
                        text=(
                            f"{action.id} makes {output.path}, and target {fid} "
                            f"lists {output.path}{_RULE} as a source"
                        ),
                        facts=(f"command:{action.commands[0]}", f"target:{fid}"),
                    ),
                )
        return tuple(warnings)


PLUGIN = CoreCustom()
"""The core.custom plugin."""
