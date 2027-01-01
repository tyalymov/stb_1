# The execution graph

`longpole report` reads one build from the store and writes `report.db`.
The report holds the facts CMake recorded and the execution graph over
them. The graph says which actions the build ran, which files they read and
wrote, which targets they belong to and what each action waited for. This page
describes how the graph is made and what it means.
[schema.md](schema.md) describes the tables, and [plugins.md](plugins.md)
says how a plugin adds to the graph.

## Stages

| Stage | Code | What it does |
|-------|------|--------------|
| capture | `longpole capture` | CMake runs it at every instrumentation hook. It stores the snippets, the compile traces, the File API reply and the test listing ([store-format.md](store-format.md)). |
| read | `longpole.records` | `report` reads the build and the operations that belong with it from the store into a run, in memory ([Reading the store](#reading-the-store)). |
| facts | `longpole.facts` | The facts of the run go into the fact tables of a new report, in one transaction. |
| graph | `longpole.core` | The core makes the action, target and file nodes and their edges, in one transaction ([Core steps](#core-steps)). |
| plugins | `longpole.pipeline` | Each selected plugin adds to the graph, in id order, each inside a savepoint ([plugins.md](plugins.md)). |
| schedule | `longpole.core.schedule` | The waits: one `waited_for` edge for each action that had to wait for another ([Waits](#waits)). |

`longpole.pipeline.write_report` runs the stages after `read` in this fixed
order. The report is written under a temporary name in the directory of
`--output` and renamed into place at the end, so a reader never sees half a
report. The core and the schedule are no plugins: they always run, and an
error in them is a bug of longpole that leaves no report.

SQLite holds the report, and the schedule loads the relations it needs into
memory. The core writes most of the graph with SQL. A step that is a set
operation, such as an edge from each compile to the source it compiled, is
one `INSERT ... SELECT`. A step that needs procedural logic reads what it
needs with queries, works in Python and writes its rows with one
`executemany`. The grouping of commands into actions and the schedule are of
that kind.

## Reading the store

### Which operations

The report covers one build, the newest in the store unless `--build` names
one: `latest`, `latest~N`, `label:<name>`, its id or a prefix of its UTC
start. With it come the configure of its key and the newest test run and install
of the key in the window of the build. The window opens when the build
starts, because the snippet of a plain `ninja` build ends after the next
command has started, and closes when the next build of the key starts. A `ctest -N` run lists tests and runs none,
so it is passed over. Each operation becomes a session of the report.

A snippet that `report` reads and cannot parse stops it: it names the file
and writes no report. It does not read the test runs older than the one it
takes. The store is then broken, and the operation has to be
fixed or pruned. Other problems cost only the part they hold, and each
gives a warning with source `store`:

- the build's configure was not recorded, so the report has no targets;
- a File API reply that cannot be read, which leaves no targets;
- the key has no `tree.json`, or it cannot be read, so the source and build
  directories and the tests are unknown;
- a test listing that cannot be read, which leaves no tests;
- a content file that is missing or cannot be read, which leaves no target
  labels;
- a trace file that is not in the store ([Compile traces](#compile-traces)).

The warnings that `capture` stored in the manifest of an operation go to
`warnings` with source `capture` and the session they belong to
([store-format.md](store-format.md#manifestjson)). They name files that
capture could not copy, tests it could not list, or a plain `ninja` or
`make` build that brought no step.

A store with no build is an error, and no report is written. The message
says when the store holds other operations, such as a configure or a test
run. Then the callback works, and the build either never ran or was a plain
`ninja` or `make` run that waits for the next `cmake` or `ctest` command to
deliver it.

### Paths

Each path is a row of `paths`: a root and a path under it.

- `source` and `build`: the path is relative to the source directory or
  the build directory, with `/` between parts and `.` for the root itself.
- `external`: anything in neither tree, such as a system header. The path
  is absolute and normalized as written. When `tree.json` does not give a
  directory, the paths under it are `external` too.

A build directory inside the source tree is `build`: the longest root wins.
`capture` resolves the symlinks of both roots, and `report` resolves no
path. A path is matched against each root as `capture` resolved it and as
the File API reply spells it, so a path that reaches a tree through another
symlink is `external`. `root_spellings` keeps those spellings, and position
0 is the resolved one.

### Targets and tests

The targets come from the File API reply that the configure kept, into
`target_facts` and the tables under it. The labels of a target come from
the content file that the configure snippet names, since the reply does
not carry them. With a multi-config generator, the reply describes every
target once per configuration; longpole reads the configuration that the
build commands name, or, when they name none, the one that the test commands
name. When that leaves none or more than one, it reads the first and warns.
A target type that longpole does not know, as a newer
CMake may write, is added to `target_types` with a `store` warning.

Interface and imported targets are facts like the others, and each target
fact gets a target node, so no edge points at a missing node. An
`INTERFACE` library has the type `INTERFACE_LIBRARY`, and an imported
target has `imported` set and keeps its own type. The target edges leaving
such a target are its interface, what a consumer inherits. Its `links` come
from `interfaceLinkLibraries`, and its `compiles_with` from
`interfaceCompileDependencies`. `links`, `orders` and `compiles_with` keep
the call that made them in `backtrace_id`. `depends` is CMake's own
`dependencies` list: what the generator makes a target wait for, with
interface libraries looked through. So `app` linking `iface` that links
`deep` has `depends` on `deep`. Use `depends` for the build order and the
other kinds to explain why.

The tests come from the newest `ctest.json` of the key taken at or before
the build: the build's own, else that of the newest earlier build, else the
configure's. A listing taken with `-C` of another configuration than the
one the commands name is passed over, also when it holds no test. A plain `ninja` or
`make` build arrives with a later hook and has no listing of its own. The
configure's listing is the last choice, because it was taken before anything
was built. A test whose program did not exist yet has no command in it
([cmake-behaviors.md](cmake-behaviors.md), row 16).

### Compile traces

A compile snippet names a trace file in `traceFile` when the project
passes `-ftime-trace` to a compiler that writes one and the query asks for
`compileTrace`. The callback stores the file in the folder of the
operation, at the path `traceFile` gives. The report does not copy traces.
A plugin gets the path of the trace of a command from its context, and the
path points into the store on this machine. When the snippet names a file
that is not in the folder, the command has no trace, and a `store` warning
says `<command key>: trace file <name> is not in <operation id>`.

## The graph

The graph has nodes and edges of the types below and no others. A plugin
adds nodes and edges of these types only. Every node and edge may have one
`ext` entry per plugin ([plugins.md](plugins.md#ext)). Every node and edge
also records its author: `plugin_id` is `NULL` for the core and names the
plugin otherwise.

### Nodes

| Type | Table | Meaning |
|------|-------|---------|
| `action` | `actions` | Something the build did: one or more commands that belong together, such as the compile of one source. |
| `file` | `files` | A file the build read or wrote. `generated` says whether the build makes it. |
| `target` | `targets` | A CMake target, with its facts in `target_facts`. |

An action has these attributes:

- `kind`: `compile`, `link`, `custom`, `test` or `install`.
- `session_id`: the session its commands ran in.
- `outcome`: `executed` or `failed`. The core gives `failed` when the last
  command exited non-zero, and `executed` otherwise.
- `test_id`: for a test only. It points at the listed test of its name. When
  the run and the listing name different configurations, as after
  `ctest -C Release` on a listing of Debug, `test_id` is `NULL`. It is also
  `NULL` when several listed tests have the name, as tests of two directories
  may: a run records the directory `ctest` ran in, not the test's. The test
  then gets no edge to a program, a target or its `add_test`.

The commands of an action are the rows of `commands` whose `action_id` is
the action. Its source, outputs, language and configuration are those of
its commands, and its span runs from the earliest start to the latest end
of its commands. An action holds nothing else that its commands measured,
and every relation is an edge.

Commands that wrap other commands make no action: `configure`, `generate`,
`build`, `cmakeBuild` and `ctest`. Their `action_id` stays `NULL`. A
wrapper spans its children and would dominate any longest path. The
exception is `cmakeInstall`: when its session recorded no per-script
`install` command, the `cmakeInstall` command is the install action, because
it is all there is.

### Keys

Every node has a stable text key in `nodes.key`. Keys come from facts and
never from the order things happened in, so two reports of one build give
the same thing the same key. A path is written `<root>:<path>`, because a
source `gen.c` and a build `gen.c` are different files.

| Node | Key |
|------|-----|
| target | `target:<File API id>` |
| compile | `compile:<File API id>:<root>:<path of the source>` |
| link | `link:<File API id>` |
| custom command | `custom:<root>:<path>` of each output, sorted and joined with `,` |
| test | `test:<name>` |
| install | `install` |
| file | `file:<root>:<path>` |

In a custom command key, a `,` or `\` in a path has a `\` before it. In a
test key, a `#` or `\` in the name has one too.

All runs of a test in a session are one action, as when `ctest --repeat`
runs it several times.

Four exceptions. A custom command with no outputs has no stable key: it
gets `custom:#<command key>`, one action per command. Each run of a test
name that is listed more than once gets `test:<name>#<command key>`. A
target name that no single target has, as in a run with no configure
recorded, stands in for the File API id in `compile:` and `link:` keys. The
same key in a later session is another action and gets `@<session kind>`
after the key.

### Edges

There is at most one edge of a type between two nodes.

| Type | Direction | Meaning |
|------|-----------|---------|
| `belongs_to` | action to target | The action builds or tests the target. |
| `writes` | action to file | The action produced the file. |
| `reads` | file to action | The action consumed the file. |
| `artifact_of` | file to target | The file is an artifact of the target. |
| `defined_in` | test action to file | The `CMakeLists.txt` that holds its `add_test` call. |
| `waited_for` | action to action | The waiter, at the source, could not start before the action it waited for ended. Only the schedule makes it. |

The schema refuses an edge whose ends have other types than the table
gives.

A `reads` edge has a kind in `edge_reads` that says how the action read
the file:

- `explicit`: an input the build declares. The core sets it for the source
  of a compile, the objects of a link and the program of a test.
- `discovered`: an input the tool found as it ran, such as a header. The
  `clang` plugin sets it for the headers in the trace of a compile
  ([plugins/clang.md](plugins/clang.md)).

A `waited_for` edge has a cause in `edge_waits` that says why the waiter
waited ([Waits](#waits)):

- `data`: it read a file the other action wrote (the file rule).
- `order`: the build tool ordered it after the other action (the target
  rule).
- `session`: it ran after the other action in one session, as tests do
  without `-j` (the session rule).

`origin` says how an edge is known:

- `measured`: read off a command, such as an output a command names.
- `matched`: joined from CMake's facts, such as a test whose program is
  an artifact of a target.
- `modeled`: derived by a rule about how the build tool schedules work.

The reason of an edge makes it checkable:

- `reason_text` is one sentence for a person.
- `edge_facts` points at the facts that make the edge true, at least one:
  rows of `commands`, `target_facts`, `target_edges` or `tests`, in
  order.
- `reason_backtrace_id` points at the backtrace of the fact, such as a
  target edge or an `add_test` call, so a client can print
  `CMakeLists.txt:49 target_link_libraries`. It is `NULL` when the fact
  has none.

Here are the edges around the custom command that generates `gen_b.c` in
the `chain` test project:

```console
$ longpole query report.db "
SELECT e.type, s.key AS source, t.key AS target, e.origin, e.reason_text
FROM edges e
JOIN nodes s ON s.id = e.source_id
JOIN nodes t ON t.id = e.target_id
WHERE e.type <> 'waited_for' AND (s.key GLOB '*gen_b*' OR t.key GLOB '*gen_b*')
ORDER BY e.id"
type        source                                          target                                          origin    reason_text
belongs_to  compile:b::@6890427a1f51a3e7e1df:build:gen_b.c  target:b::@6890427a1f51a3e7e1df                 measured  build:5 names target b
belongs_to  custom:build:gen_b.c                            target:b::@6890427a1f51a3e7e1df                 matched   custom:build:gen_b.c makes a generated source of target b::@6890427a1f51a3e7e1df
writes      custom:build:gen_b.c                            file:build:gen_b.c                              measured  custom:build:gen_b.c wrote gen_b.c
writes      compile:b::@6890427a1f51a3e7e1df:build:gen_b.c  file:build:CMakeFiles/b.dir/gen_b.c.o           measured  compile:b::@6890427a1f51a3e7e1df:build:gen_b.c wrote CMakeFiles/b.dir/gen_b.c.o
reads       file:build:gen_b.c                              compile:b::@6890427a1f51a3e7e1df:build:gen_b.c  measured  build:5 compiled gen_b.c
reads       file:build:CMakeFiles/b.dir/gen_b.c.o           link:b::@6890427a1f51a3e7e1df                   matched   link:b::@6890427a1f51a3e7e1df links the objects its target's compiles wrote
```

## Core steps

`core.build` runs three steps in one transaction, after the facts are
written.

1. Actions, in Python (`core/actions.py`). Queries read the commands in
   start order, with their outputs. Python groups them by session and key, applies the wrapper
   rule and the `cmakeInstall` stand-in, and writes `nodes`, `actions` and
   the `action_id` of each command.
2. Targets, in SQL (`core/actions.py`). One `INSERT ... SELECT` gives every
   row of `target_facts` a node, imported targets too.
3. Edges, in SQL (`core/edges.py`). Each rule is one `SELECT` with a row
   for each edge and fact. Three statements write the rows of a rule: the
   edges, their read kinds and their facts.

The rules of the edges, in the order they run:

| Edge | From, to | Origin | The rule |
|------|----------|--------|----------|
| `belongs_to` | compile, link to target | measured | The first command names a target that one non-imported target has. |
| `belongs_to` | custom to target | measured | A command names the target, as a build event (`PRE_BUILD`, `PRE_LINK`, `POST_BUILD`) does. |
| `belongs_to` | custom to target | matched | The command names no target, and the target lists one of its outputs as a generated source. |
| `belongs_to` | custom to target | matched | The command names no target, it makes an output `<path>`, and the target lists `<path>.rule`. This is how CMake shows a custom target whose `DEPENDS` has the output. |
| `writes` | action to file | measured | The action did not fail, and a command of it that did not exit non-zero names the file as an output. Each such command is a fact, also one that only prepares the file, as a dependency scan or `rm -f` does. |
| `reads` | file to compile | measured | The source of the compile. |
| `artifact_of` | file to target | measured | The File API lists the artifact of a non-imported target. |
| `reads` | file to link | matched | An object that a compile of the same target wrote. |
| `defined_in` | test to file | measured | The file of the `add_test` call, frame 0 of its backtrace. |
| `reads` | file to test | matched | The program of the test, when it is an artifact of a non-imported target. |
| `belongs_to` | test to target | matched | The target whose artifact the test runs. |

Every `reads` edge of the core has the kind `explicit`. A file gets a node
before the `writes` rule runs. It gets one when an action wrote it or a
compile read it. It also gets one when a non-imported target lists it as an
artifact, or when a test that ran was defined in it. `generated` is 1 when a
target lists the file as a generated source, or a command names it as an
output and neither the command nor its action failed. The size of a file
stays in `command_outputs`, once per command that names it.

No core step joins commands by their command lines. The links between
commands come from CMake's own facts: the target graph, the test listing
and the outputs the snippets recorded. A link reads only the objects that
its own target compiled, so the objects it takes from another target (an
`OBJECT` library, `$<TARGET_OBJECTS:...>`) are not seen as reads. The link
still waits for them through the target rule of the schedule. The
`objectDependencies` of the File API could close this gap later.

A compile has no read of the precompiled header it uses. So it does not wait
for the compile that made the header, and the critical path can miss that
wait.

## Waits

The schedule (`core/schedule.py`) runs after the plugins, because it reads
what they added too. It is Python over queries. It reads the actions with
their spans, the `reads`, `writes` and `belongs_to` edges with their facts,
and the target facts and target edges with the first frame of each
backtrace. Then it writes the `waited_for` edges with `edge_waits`,
`edge_facts` and `reason_backtrace_id`, and its warnings, in one
transaction.

The schedule models Ninja: unlimited cores, and a command starts when what
it needs has ended. A longest path over `waited_for`, with each action
weighted by its elapsed span, is the longest chain in the modeled waits. A
span includes the gaps between the commands of an action, such as between a
module scan and its compile. A wait may overlap by up to 2 ms in the
measured times.

There are three rules, listed strongest first. When several give the same
pair, the strongest reason is kept, and it gives the cause:

1. File (`data`): an action that reads a file waits for each action that
   wrote it. The facts are those of both edges. The text names actions by
   what they work on, as in `link app reads CMakeFiles/app.dir/main.cpp.o,
   written by compile main.cpp`. The rule takes every `reads` edge, of any
   kind, from the core or a plugin. So with the `clang` plugin, a compile
   that included a generated header waits for the command that wrote it.
2. Target (`order`). Ninja orders work by the build order CMake computed,
   which the File API gives as the `depends` target edges, so those edges
   decide who waits. Let D be a target that T is ordered after, directly or
   through other `depends` edges:
   - A compile of T waits for the custom commands of T and of D. It does
     not wait for their build events (`PRE_BUILD`, `PRE_LINK`,
     `POST_BUILD`), because Ninja runs them inside the link, and a compile
     is not ordered after that. A utility target has no link, so a compile
     waits for all of its commands.
   - A link of T waits for what D ends with: its links and build events,
     or, when D has no link, its compiles and all its custom commands,
     build events too. A dependency with no actions,
     such as an interface library, adds nothing, because `depends` already
     names the targets behind it.
   - A custom command of T waits for what D ends with, as a link does. This
     is how a generator that needs a tool, or a library linked first, is
     ordered.
   - A build event of T is ordered by the measured times. One that ended
     before the link started waits for the compiles of T, and the link
     waits for it (`PRE_BUILD`, `PRE_LINK`). One that started after the
     link ended waits for the link (`POST_BUILD`). When the event and the
     link overlap, the one that started first goes first, if it ended at
     most 2 ms after the other started. When the times do not tell which
     ran first, there is no wait between them. In a utility target, a
     build event waits for the other custom commands of T. The rule
     proposes only a wait the times allow, so a build event never causes a
     dropped-wait warning.

   The facts are the `target_edges` of the chain. When a `links`, `orders`
   or `compiles_with` edge joins the two targets, `reason_backtrace_id` is
   its backtrace and the text names it, as in `c links b
   (CMakeLists.txt:50 target_link_libraries)`. When the dependency exists
   only as `depends`, the text says `CMake orders c after a`.
3. Session (`session`): tests of one session that never overlapped ran one
   after another, as `ctest` does without `-j`. Each waits for the one
   before.

The text of every reason uses target names and paths relative to their
root. A build event reads `custom command b.stamp is a build event of b,
run before its link`. Node keys and File API ids are in the facts and in
the ends of the edge, not in the text.

A wait is dropped when the measured times rule it out: the action waited
for ended more than 2 ms after the waiter started. This is how a wait that
the file or target rules propose in the wrong direction goes. Cycles can
come only from bad data, and the weakest edge of each is dropped. Both give
a `schedule` warning, such as `2 target waits dropped: the measured times
rule them out`.

A custom target that the build owns through `DEPENDS` is found by its
`.rule` source. CMake 4.3.4 and 4.4.4 list `<output>.rule` next to the
output under Ninja and Unix Makefiles alike. A custom command belongs to
nothing when it names no target and its outputs match neither a generated
source nor a rule file. The target rule adds no waits for it, but a reader of
its output can still wait for it through the file rule.

Some waits are not modeled. The snippets give a custom command no inputs,
so its `DEPENDS` are unknown. Ninja makes a compile wait for the link of a
tool named by `add_dependencies`, and the schedule misses that. The
`DEPENDS` and `FIXTURES_*` of tests are not read. Makefile generators build
a whole target before the next one starts, so they wait for more than
Ninja does. Under them, a compile of T also waits for the build events of
its dependencies. The graph models the Ninja waits, which
hold under Makefiles too, and misses the extra ones.

## Warnings and failures

The core steps and the schedule warn about things that are wrong but not
fatal. Their warnings go to `warnings` with source `graph` or `schedule`,
after those of the store, and `report` also logs them. The graph gives
each warning once. These are its warnings:

- a target name that several targets share, or one the run lacks;
- a compile or link without a target or source, or a test command without
  a test name, which makes no action;
- a key that repeats in a later session;
- a custom command that names a target the run lacks;
- a file that two actions write;
- a test that ran but is not in the test listing, is listed for another
  configuration, or has a name listed more than once.

The schedule warns about waits that the measured times rule out and about
cycles it broke.

An error in the facts or in a core step is a bug of longpole. `report`
stops and logs the error. The file at `--output` stays as it was, and the
exit code is 1.

A plugin returns its own warnings from `enrich`, and they go to `warnings`
with source `plugin`. A plugin that fails leaves nothing in the graph
([plugins.md](plugins.md#when-a-plugin-fails)).
