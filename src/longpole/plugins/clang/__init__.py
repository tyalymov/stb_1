"""The ``clang`` plugin: where Clang spends its compile time, from ``-ftime-trace``.

It is not built in: select it with ``--plugins "core.*,clang"``. CMake attaches
the trace of a compile only when the project passes ``-ftime-trace`` to Clang
and CMake is 4.4 or newer; see ``docs/cmake-behaviors.md``.

Enrich reads the traces that ``core.cmake`` attached and writes:

- ``ext["clang"]`` on each compile action: the compiler, frontend, backend and
  include totals, and the longest phases;
- a ``clang.header`` node for each header, shared by all compiles;
- a ``clang.includes`` edge from a compile action to each header it included,
  with the time of that header in that compile. There are no edges between
  headers: which header pulls in which differs from compile to compile
  because of include guards.

All times are integer microseconds, as in the trace; a header that costs
under a millisecond is the common case. The ``clang.includes`` edges have a
type of their own so that no core stage takes them for a dependency.

A trace that cannot be used is a warning, not a failure: the plugin fails
only on its own bugs.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import PurePosixPath

from longpole import __version__
from longpole.enriched import ActionNode, PluginNode, Reason
from longpole.paths import PathRoots, RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, EnrichContext
from longpole.plugins.clang.trace import Include, summarize
from longpole.run import Attachment, Command

ID = "clang"

TRACE_KIND = "cmake-compile-trace"
"""Attachment kind ``core.cmake`` gives to a compile trace; it says where the file is from."""

HEADER_TYPE = f"{ID}.header"
INCLUDES_EDGE = f"{ID}.includes"


class Clang:
    """Plugin that reads ``-ftime-trace`` documents attached to compile actions.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first; the compile actions come from them.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ("core.actions",)

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Write the phases of each traced compile, its headers and the include edges."""
        by_command: dict[str, ActionNode] = {}
        for node in ctx.nodes("action"):
            if isinstance(node, ActionNode) and node.kind == "compile":
                for command_id in node.commands:
                    by_command[command_id] = node
        commands = {command.id: command for command in ctx.run.commands}
        roots = PathRoots.of(build_dir=ctx.run.run.build_dir, source_root=ctx.run.run.source_root)
        warnings: list[str] = []
        traced: set[str] = set()
        for attachment in ctx.attachments(TRACE_KIND):
            action = by_command.get(attachment.command or "")
            if action is None:
                warnings.append(f"trace {attachment.id} belongs to no compile action, skipped")
            elif action.id in traced:
                warnings.append(
                    f"{action.id} has more than one trace; kept the first, skipped {attachment.id}"
                )
            elif self._enrich_one(
                ctx, attachment, action, commands[attachment.command or ""], roots, warnings
            ):
                traced.add(action.id)
        return tuple(warnings)

    def _enrich_one(
        self,
        ctx: EnrichContext,
        attachment: Attachment,
        action: ActionNode,
        command: Command,
        roots: PathRoots,
        warnings: list[str],
    ) -> bool:
        """Add one trace to the graph; say whether it was used."""
        try:
            document = json.loads(ctx.attachment_path(attachment.id).read_text(encoding="utf-8"))
            summary = summarize(document)
        except (OSError, ValueError) as exc:  # a pruned file, bad JSON, another format
            warnings.append(f"trace {attachment.id} skipped: {exc}")
            return False
        base = ctx.run.run.absolute(command.working_dir)
        costs: dict[RootedPath, Include] = {}
        for include in summary.includes:
            try:
                rooted = roots.rooted(include.path, base=base)
            except ValueError:  # a relative path, and the compile has no directory to join it to
                warnings.append(
                    f"{attachment.id}: header {include.path} skipped, no base directory"
                )
                continue
            seen = costs.get(rooted)
            costs[rooted] = (
                include
                if seen is None
                else Include(
                    path=rooted.path,
                    us=seen.us + include.us,
                    self_us=seen.self_us + include.self_us,
                    count=seen.count + include.count,
                )
            )
        ctx.set_ext(
            action.id,
            {
                "attachment": attachment.id,
                "compiler_us": summary.compiler_us,
                "frontend_us": summary.frontend_us,
                "backend_us": summary.backend_us,
                "headers_us": summary.headers_us,
                "headers": len(costs),
                "phases": [asdict(phase) for phase in summary.phases],
            },
        )
        compiling = action.source.path if action.source else action.id
        for path, include in costs.items():
            header = f"{HEADER_TYPE}:{path.root}:{path.path}"
            if ctx.node(header) is None:
                ctx.add_node(PluginNode(id=header, type=HEADER_TYPE, attrs={"path": asdict(path)}))
            edge = ctx.add_edge(
                INCLUDES_EDGE,
                action.id,
                header,
                origin="measured",
                reason=Reason(
                    text=(
                        f"compiling {compiling} spent {include.us / 1000:.1f} ms "
                        f"in {PurePosixPath(path.path).name} (-ftime-trace)"
                    ),
                    facts=(f"attachment:{attachment.id}", f"command:{command.id}"),
                ),
            )
            ctx.set_ext(
                edge, {"us": include.us, "self_us": include.self_us, "count": include.count}
            )
        return True


PLUGIN = Clang()
