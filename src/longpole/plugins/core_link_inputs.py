"""The ``core.link_inputs`` plugin: which compiled objects a link consumed.

A link of a target consumes the objects its own compiles produced. That is
matched from facts the run already has (the target each command named and the
files the compiles wrote), never from the link's command line. Objects of
another target, as in an ``OBJECT`` library, are not found: that needs the
File API's object dependencies, which the run does not carry yet.
"""

from __future__ import annotations

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext

ID = "core.link_inputs"


class CoreLinkInputs:
    """Plugin that adds a ``reads`` edge from each object to the link of its own target.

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
    reads: tuple[str, ...] = ("action", "target", "belongs_to", "reads")
    writes: tuple[str, ...] = ("file", "reads")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add ``reads`` edges from compile outputs to the links of the same target."""
        actions = {a.id: a for a in ctx.nodes("action") if isinstance(a, ActionNode)}
        # Another plugin may tie actions to nodes of its own with belongs_to; only targets count.
        targets = {t.id for t in ctx.nodes("target")}
        for link in actions.values():
            if link.kind != "link":
                continue
            for belongs in ctx.edges("belongs_to", source=link.id):
                if belongs.target not in targets:
                    continue
                for member in ctx.edges("belongs_to", target=belongs.target):
                    compile_ = actions.get(member.source)
                    if compile_ is None or compile_.kind != "compile":
                        continue
                    for output in compile_.outputs:
                        file_id = ctx.file(output)
                        if ctx.edges("reads", source=file_id, target=link.id):
                            continue
                        ctx.add_edge(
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
        return ()


PLUGIN = CoreLinkInputs()
"""The core.link_inputs plugin."""
