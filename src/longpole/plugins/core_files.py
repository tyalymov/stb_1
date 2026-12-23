"""The ``core.files`` plugin: which action wrote or read which file, and whose artifact it is.

The actions of ``core.actions`` know their commands but not the files between
them. This plugin adds a ``file`` node for each file an action wrote, each
source a compile read and each artifact the File API lists, and joins them with
``writes``, ``reads`` and ``artifact_of`` edges. ``core.schedule`` and
``core.sizes`` start from these edges. It reads the actions, the commands of
``ctx.run`` and the targets of the File API.

Example: the project of :mod:`longpole.plugins.core_actions` with a custom
command that generates version.h, which main.c includes. The parts that matter
here:

    src/CMakeLists.txt
        add_custom_command(OUTPUT version.h ... DEPENDS version.h.in)
        add_library(util STATIC util.c)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)

Before the plugin, the graph has the actions, each with the commands under it
and the outputs they recorded. ``@6890...`` is the File API id of the ``src``
directory, shortened:

    action                                 commands             source  outputs
    compile:util::@6890...:source:util.c   build:1              util.c  CMakeFiles/util.dir/util.c.o
    link:util::@6890...                    build:2 .. build:5   -       libutil.a
    custom:build:version.h                 build:6              -       version.h
    compile:app::@6890...:source:main.c    build:7              main.c  CMakeFiles/app.dir/main.c.o
    link:app::@6890...                     build:8              -       app
    test:app_runs                          test:1               -       -
    install                                install:0            -       -

After it, seven file nodes and these edges, all measured. Sizes are in bytes;
a source has none:

    file:source:util.c  --reads-->  compile:util::@6890...:source:util.c
        "build:1 compiled util.c"
    compile:util::@6890...:source:util.c  --writes-->  file:build:CMakeFiles/util.dir/util.c.o  512
        "build:1 wrote CMakeFiles/util.dir/util.c.o"
    link:util::@6890...  --writes-->  file:build:libutil.a  696
        "build:2, build:3, build:4, build:5 wrote libutil.a"
    file:build:libutil.a  --artifact_of-->  target:util::@6890...
        "the File API lists libutil.a as an artifact of util"

    custom:build:version.h  --writes-->  file:build:version.h  18
        "build:6 wrote version.h"

    file:source:main.c  --reads-->  compile:app::@6890...:source:main.c
        "build:7 compiled main.c"
    compile:app::@6890...:source:main.c  --writes-->  file:build:CMakeFiles/app.dir/main.c.o  576
        "build:7 wrote CMakeFiles/app.dir/main.c.o"
    link:app::@6890...  --writes-->  file:build:app  16880
        "build:8 wrote app"
    file:build:app  --artifact_of-->  target:app::@6890...
        "the File API lists app as an artifact of app"

The test and the install wrote no file and get no edge here. The compile of
main.c reads version.h too, but its snippet names only the source, so there is
no edge for the header.

The rules behind it:

* Everything here is measured. An action's outputs are what its commands
  recorded as written, a compile's source is what its snippet names, and a
  target's artifacts are what the File API lists. Command lines are not parsed.
* A ``writes`` edge names, as facts, every command of the action that wrote the
  file, as the four commands of the util link above.
* A link's output and the target's artifact are one node, because both name the
  same rooted path, as ``file:build:libutil.a`` above.
* A file that two actions write gives a warning. Its size is the one the writer
  that ended last recorded.
* Artifacts of imported targets are outside the build and get no edge.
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
