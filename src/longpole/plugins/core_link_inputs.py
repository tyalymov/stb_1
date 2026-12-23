"""The ``core.link_inputs`` plugin: which compiled objects a link consumed.

``core.files`` knows which file each action wrote, but a link's snippet does
not record what it read. Without a ``reads`` edge from an object to its link,
``core.schedule`` cannot see that a link waited for its compiles. This plugin
adds that edge. It reads the actions, the targets, the ``belongs_to`` edges and
the ``reads`` edges already there, and writes ``reads`` edges.

A link of a target consumes the objects its own compiles produced. That is
matched from facts the run already has (the target each command named and the
files the compiles wrote), never from the link's command line.

Example: the project of :mod:`longpole.plugins.core_actions` with a custom
command that generates version.h, which main.c includes. The parts that matter
here:

    src/CMakeLists.txt
        add_library(util STATIC util.c)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
        target_link_libraries(app PRIVATE util)

Before the plugin, each target has its actions, and each compile its object.
``@6890...`` is the File API id of the ``src`` directory, shortened:

    target:util::@6890...
    |-- compile:util::@6890...:source:util.c  (build:1)
    |       outputs build:CMakeFiles/util.dir/util.c.o
    `-- link:util::@6890...                   (build:2 .. build:5)

    target:app::@6890...
    |-- custom:build:version.h                (build:6)
    |-- compile:app::@6890...:source:main.c   (build:7)
    |       outputs build:CMakeFiles/app.dir/main.c.o
    |-- link:app::@6890...                    (build:8)
    `-- test:app_runs                         (test:1)

After it, two matched edges, each from an object to the link of its own target:

    file:build:CMakeFiles/util.dir/util.c.o  --reads-->  link:util::@6890...
        "link:util::@6890... links the objects its target's compiles wrote"
        facts: command:build:1, command:build:2

    file:build:CMakeFiles/app.dir/main.c.o  --reads-->  link:app::@6890...
        "link:app::@6890... links the objects its target's compiles wrote"
        facts: command:build:7, command:build:8

The custom action and the test of app are not compiles and add nothing.
``libutil.a``, which the app link also reads, gets no edge: it is not an object
of app's own compiles. ``core.schedule`` orders that link after util from the
File API's target dependencies instead.

The rules behind it:

* Only compiles of the same target count, through ``belongs_to`` edges to a
  ``target`` node. Another plugin may tie actions to nodes of its own with
  ``belongs_to``; those are ignored.
* Every output of such a compile is read by the link.
* An edge that is already there is not added again.
* Objects of another target, as in an ``OBJECT`` library, are not found: that
  needs the File API's object dependencies, which the run does not carry yet.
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
