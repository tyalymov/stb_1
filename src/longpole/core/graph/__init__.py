r"""The first part of the core: builds the execution graph out of the facts of the run.

The run holds facts: one command for each snippet CMake wrote, the targets of
the File API and the test listing. :func:`build` turns them into the graph
that the plugins and the analysis read. It reads only ``graph.run``, and it
runs first, before any plugin. The selected plugins may then add nodes and
edges of the model, and :mod:`longpole.core.analysis.schedule` adds what each
action waited for.

:func:`build` makes three of the node types of the model:

    node    what it is
    action  something the build did: a compile, a link, a custom command, a test
            or the install; one or more commands that belong together
    target  a CMake target, by its File API id
    file    a file of the build: a source, an intermediate (an object, a generated
            header) or an artifact; with its size when a command wrote it

and five of its edge types; each ``reads`` it makes has kind ``explicit``:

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
        #define DEMO_VERSION "1.0"
    src/util.c
        int util_answer(void) { return 42; }
    src/main.c
        #include <stdio.h>
        #include "version.h"
        int util_answer(void);
        int main(void) {
          printf("demo %s: %d\n", DEMO_VERSION, util_answer());
          return 0;
        }

built and measured in ``/tmp/lp-demo2`` with:

    longpole enable /tmp/lp-demo2/build --store /tmp/lp-demo2/store
    cmake -S /tmp/lp-demo2/src -B /tmp/lp-demo2/build -G Ninja \
        -DCMAKE_C_COMPILER=/usr/bin/clang -DCMAKE_C_FLAGS=-ftime-trace
    cmake --build /tmp/lp-demo2/build
    cd /tmp/lp-demo2/build && ctest
    cmake --install /tmp/lp-demo2/build --prefix /tmp/lp-demo2/inst
    longpole analyze --store /tmp/lp-demo2/store

The run that ``analyze`` loads has one command for each snippet CMake wrote
(compiler flags left out):

    id           role          target  command                                     ms
    configure:0  configure     -       cmake -S /tmp/lp-demo2/src ...            1613
    configure:1  generate      -       cmake -S /tmp/lp-demo2/src ...             387
    build:0      cmakeBuild    -       cmake --build /tmp/lp-demo2/build          950
    build:1      compile       util    clang ... -c /tmp/lp-demo2/src/util.c       20
    build:2      link          util    cmake -E rm -f libutil.a                     7
    build:3      link          util    ar qc libutil.a .../util.c.o               377
    build:4      link          util    ranlib libutil.a                           365
    build:5      link          util    cmake -E touch libutil.a                     7
    build:6      custom        -       cmake -E copy .../version.h.in version.h     7
    build:7      compile       app     clang ... -c /tmp/lp-demo2/src/main.c       35
    build:8      link          app     clang ... main.c.o -o app libutil.a         32
    test:0       ctest         -       ctest                                      250
    test:1       test          -       /tmp/lp-demo2/build/app  (test app_runs)   229
    install:0    cmakeInstall  -       cmake --install /tmp/lp-demo2/build ...      4

The File API gives two targets. ``@6890...`` is the File API id of the
``src`` directory, shortened:

    target          sources                                       artifacts
    app::@6890...   source:main.c, build:version.h (generated),   build:app
                    build:version.h.rule (generated)
    util::@6890...  source:util.c                                 build:libutil.a

The test listing has one test: ``app_runs``, program ``build:app``, defined
by ``add_test`` at ``source:CMakeLists.txt:11``.

:func:`build` makes this graph of 7 actions, 2 targets, 8 files and 19 edges.
An arrow down is the edge named next to it; an edge to the right goes to the
node at its end:

    file:source:util.c
      | reads (explicit)
      v
    compile:util::@6890...:source:util.c    --belongs_to-->  target:util::@6890...
      | writes
      v
    file:build:CMakeFiles/util.dir/util.c.o
      | reads (explicit)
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
      | reads (explicit)
      v
    compile:app::@6890...:source:main.c     --belongs_to-->  target:app::@6890...
      | writes
      v
    file:build:CMakeFiles/app.dir/main.c.o
      | reads (explicit)
      v
    link:app::@6890...                      --belongs_to-->  target:app::@6890...
      | writes
      v
    file:build:app                          --artifact_of--> target:app::@6890...
      | reads (explicit)
      v
    test:app_runs                           --belongs_to-->  target:app::@6890...
                                            --defined_in-->  file:source:CMakeLists.txt

    install

Nothing in the core records that main.c includes version.h, so there is no
edge between them; the schedule orders the two from the target. The ``clang``
plugin can add that read from the compile's trace, see
:mod:`longpole.plugins.clang`. The link of app reads
``libutil.a`` too, but no fact says so; the schedule orders it after util
from the File API's target dependencies.

The work is done by five steps, each a plain function over the graph in a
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
for step 4, so no step reads the graph. Steps 2 to 5 need only the actions of
step 1 and ``graph.run``, so their order changes no edge; it is fixed so that
the graph is built the same way every time. A step that raises is a bug of
longpole, and ``analyze`` stops with it.

Because the steps see only the actions of step 1, a plugin that adds actions
of its own has to add their files and edges itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from longpole.core.graph.actions import add_actions
from longpole.core.graph.custom import add_custom_targets
from longpole.core.graph.files import add_files
from longpole.core.graph.link_inputs import add_link_inputs
from longpole.core.graph.tests import add_test_edges

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph


def build(graph: ExecutionGraph) -> tuple[str, ...]:
    """Run the steps in order on an empty graph; return their warnings, each after ``graph: ``."""
    warnings: list[str] = []
    actions, targets = add_actions(graph, warnings)
    add_custom_targets(graph, actions, warnings)
    add_files(graph, actions, warnings)
    add_link_inputs(graph, actions, targets)
    add_test_edges(graph, actions, warnings)
    return tuple(f"graph: {warning}" for warning in warnings)
