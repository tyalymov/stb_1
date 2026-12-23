"""The ``core.execution_graph`` plugin: builds the execution graph out of the facts of the run.

The run holds facts: one command for each snippet CMake wrote, the targets of
the File API and the test listing. This plugin turns them into the graph that
every other analyzer reads. It reads only ``ctx.run`` and declares no reads,
so no plugin has to run before it and no other plugin can form a cycle with it.
``core.schedule`` then adds to the same graph what each action waited for, and
other plugins may add nodes and edges of their own.

The graph has three types of node:

    node    what it is
    action  something the build did: a compile, a link, a custom command, a test
            or the install; one or more commands that belong together
    target  a CMake target, by its File API id
    file    a file of the build: a source, an intermediate (an object, a generated
            header) or an artifact; with its size when a command wrote it

and five types of edge:

    edge         from -> to           meaning
    belongs_to   action -> target     the action builds or tests the target
    writes       action -> file       the action produced the file
    reads        file -> action       the action consumed the file
    artifact_of  file -> target       the File API lists the file as an artifact of
                                      the target: what the target is built for,
                                      such as a program or a library
    defined_in   test action -> file  the CMakeLists.txt that holds its add_test

Each edge has an origin, ``measured`` when a record states it (a snippet names
the target) or ``matched`` when two records are joined (an output path equals a
generated source), and a reason that names the facts behind it.

Example, a project of four files:

    src/CMakeLists.txt
        cmake_minimum_required(VERSION 4.3)
        project(demo C)
        add_custom_command(OUTPUT version.h
          COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/version.h.in version.h
          DEPENDS version.h.in)
        add_library(util STATIC util.c)
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
        target_include_directories(app PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
        target_link_libraries(app PRIVATE util)
        enable_testing()
        add_test(NAME app_runs COMMAND app)        # line 11
        install(TARGETS app RUNTIME DESTINATION bin)
    src/version.h.in
        #define VERSION 1
    src/util.c
        int util(void){return 0;}
    src/main.c
        #include "version.h"
        int util(void);
        int main(void){return util() + VERSION - 1;}

built and measured in ``/tmp/lp-demo2`` with:

    longpole enable build --store store
    cmake -S src -B build -G Ninja -DCMAKE_C_COMPILER=/usr/bin/clang -DCMAKE_C_FLAGS=-ftime-trace
    cmake --build build
    ctest --test-dir build
    cmake --install build --prefix inst
    longpole analyze --store store

The run that ``analyze`` loads has one command for each snippet CMake wrote
(compiler flags left out):

    id           role          target  command                                     ms
    configure:0  configure     -       cmake -S src -B build -G Ninja ...         465
    configure:1  generate      -       cmake -S src -B build -G Ninja ...          18
    build:0      cmakeBuild    -       cmake --build build                        292
    build:1      compile       util    clang ... -c /tmp/lp-demo2/src/util.c       26
    build:2      link          util    cmake -E rm -f libutil.a                     9
    build:3      link          util    ar qc libutil.a .../util.c.o                32
    build:4      link          util    ranlib libutil.a                            16
    build:5      link          util    cmake -E touch libutil.a                    10
    build:6      custom        -       cmake -E copy .../version.h.in version.h     9
    build:7      compile       app     clang ... -c /tmp/lp-demo2/src/main.c       29
    build:8      link          app     clang ... main.c.o -o app libutil.a         37
    test:0       ctest         -       ctest --test-dir build                     270
    test:1       test          -       /tmp/lp-demo2/build/app  (test app_runs)   256
    install:0    cmakeInstall  -       cmake --install build --prefix inst          4

The File API gives two targets. ``@6890...`` is the File API id of the
``src`` directory, shortened:

    target          sources                                       artifacts
    app::@6890...   source:main.c, build:version.h (generated),   build:app
                    build:version.h.rule (generated)
    util::@6890...  source:util.c                                 build:libutil.a

The test listing has one test: ``app_runs``, program ``build:app``, defined
by ``add_test`` at ``source:CMakeLists.txt:11``.

The plugin makes this graph of 7 actions, 2 targets, 8 files and 19 edges.
An arrow down is the edge named next to it; an edge to the right goes to the
node at its end:

    file:source:util.c
      | reads
      v
    compile:util::@6890...:source:util.c    --belongs_to-->  target:util::@6890...
      | writes
      v
    file:build:CMakeFiles/util.dir/util.c.o
      | reads
      v
    link:util::@6890...                     --belongs_to-->  target:util::@6890...
      | writes
      v
    file:build:libutil.a                    --artifact_of--> target:util::@6890...

    custom:build:version.h                  --belongs_to-->  target:app::@6890...
      | writes
      v
    file:build:version.h

    file:source:main.c
      | reads
      v
    compile:app::@6890...:source:main.c     --belongs_to-->  target:app::@6890...
      | writes
      v
    file:build:CMakeFiles/app.dir/main.c.o
      | reads
      v
    link:app::@6890...                      --belongs_to-->  target:app::@6890...
      | writes
      v
    file:build:app                          --artifact_of--> target:app::@6890...
      | reads
      v
    test:app_runs                           --belongs_to-->  target:app::@6890...
                                            --defined_in-->  file:source:CMakeLists.txt

    install

Nothing records that main.c includes version.h, so there is no edge between
them; ``core.schedule`` orders the two from the target. The link of app reads
``libutil.a`` too, but no fact says so; ``core.schedule`` orders it after util
from the File API's target dependencies.

The work is done by five steps, each a plain function over the context in a
module of its own, in a fixed order:

1. :func:`.actions.add_actions`: the actions, and ``belongs_to`` from each
   compile and link to the target its snippet names.
2. :func:`.custom.add_custom_targets`: ``belongs_to`` from each custom action.
3. :func:`.files.add_files`: the files, with ``writes``, ``reads`` from a
   source to its compile, and ``artifact_of``.
4. :func:`.link_inputs.add_link_inputs`: ``reads`` from each object to the
   link of its target.
5. :func:`.tests.add_test_edges`: ``defined_in``, ``reads`` and
   ``belongs_to`` of each test.

Step 1 comes first because every other step starts from its actions. It hands
them to the later steps as values, with the target of each compile and link
for step 4, so no step reads the graph and the plugin declares no reads.
Steps 2 to 5 need only the actions of step 1 and ``ctx.run``, so their order
changes no edge; it is fixed so that the graph is built the same way every
time. The warnings of all steps go out together. A step that raises fails the
whole plugin, and the engine removes everything the plugin added, the earlier
steps' part too.

Because the steps see only the actions of step 1, a plugin that adds actions
of its own has to add their files and edges itself.
"""

from __future__ import annotations

from longpole import __version__
from longpole.core.graph.actions import add_actions
from longpole.core.graph.custom import add_custom_targets
from longpole.core.graph.files import add_files
from longpole.core.graph.link_inputs import add_link_inputs
from longpole.core.graph.tests import add_test_edges
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext

ID = "core.execution_graph"


class CoreExecutionGraph:
    """Plugin that builds the graph of actions, targets and files from the run.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = (
        "action",
        "target",
        "file",
        "belongs_to",
        "writes",
        "reads",
        "artifact_of",
        "defined_in",
    )

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Run the steps in order and return the warnings of all of them."""
        warnings: list[str] = []
        actions, targets = add_actions(ctx, warnings)
        add_custom_targets(ctx, actions, warnings)
        add_files(ctx, actions, warnings)
        add_link_inputs(ctx, actions, targets)
        add_test_edges(ctx, actions, warnings)
        return tuple(warnings)


PLUGIN = CoreExecutionGraph()
"""The core.execution_graph plugin."""
