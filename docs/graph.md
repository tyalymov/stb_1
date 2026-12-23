# The run and the execution graph

`longpole analyze` reads one build and the operations that belong with it from
the store into a run. This is core code (`longpole.records`), not a plugin.
Plugins build the execution graph over the run, read both, and write the
report. All of this happens in memory: nothing but the report is written to
disk. This page describes what a plugin sees. The Python types are in
`longpole.run` (the run) and `longpole.graphtypes` (the graph); how a plugin
reaches them is in [plugins.md](plugins.md).

## The run

| Field | Meaning |
|-------|---------|
| `header` | The `BuildHeader` the report gets too: `build` (the build's operation name), `key`, `tree` (`build_dir`, `cmake_version`, `generator`), `source_dir`, `source_root`, `labels` (union of the operations' labels), `tool_version`; `build_dir` and `absolute(path)` read it. `build`, `key` and `tree` are `None` for a store without a build; `source_dir` is also `None` without a configure. |
| `roots` | The `PathRoots` of the run: every way the source root and the build directory were written (as CMake wrote them and resolved through symlinks), so that plugins classify paths by text: a plugin roots many paths, such as every header of every compile trace, and looking each one up would ask the file system every time. |
| `sessions` | One per operation of the pass, in pipeline order (configure, build, test, install): `kind`, `operation` (its id in the store, such as `<key>/build/<op time>`), `start_ms`, `duration_ms`, `host` (from the manifest's `host`, `None` without it; `logical_cpus` is the machine's core count). The time is the span of the session's commands. |
| `targets` | `nodes` (`id`, `name`, `type`, `imported`, `labels`, `defined_at`, `artifacts`, `sources`) and `edges` (`kind`, `target`, `dependency`, `fragment`, `backtrace`). Edge kinds: `links`, `orders`, `compiles_with`, `depends`. An edge whose `dependency` is `None` carries a `fragment` instead: a link item that is no target, such as `-lm`. |
| `commands` | One per snippet: `id` (`<session>:<n>`, numbered in the order the commands started), `session`, `role`, `command_line`, `argv`, `working_dir`, `result`, `start_ms`, `duration_ms`, `outputs`, `target`, `source`, `language`, `config`, `test_name`, `metrics`, `host_load`, `extra`, `trace`. `extra` holds the snippet fields that have no field of their own: `stdout`, `stderr`, `targetLabels`, `cmakeContent`, `traceFile` and whatever a newer CMake adds. `target` is the target name as the snippet gives it, `None` for a custom command that belongs to no target; commands are tied to targets by that name, and custom commands through their `outputs`. `command_line` is the line as CMake wrote it. CMake does not shell-quote it, so `argv`, a split of it, is a guess meant for display; read `command_line` for facts. `trace` is the command's compile trace in the store; see [Compile traces](#compile-traces). |
| `tests` | The test listing: `name`, `config`, `argv`, `program`, `working_dir`, `defined_at`, `properties`. |
| `warnings` | What reading the store turned up, for the report to show. |

Times are integer milliseconds since the Unix epoch.

### Paths

A run holds no path as written on the capture machine. A path is a
`RootedPath(root, path)`:

- `source` and `build`: `path` is POSIX and relative to the source root or the
  build directory, and `.` for the root itself.
- `external`: anything in neither tree, such as a system header. `path` is
  absolute and resolved through symlinks (`realpath`), so it is the file's real
  location on the capture machine.

The source root is `--repo-root` when given and the project's source dir
otherwise, so a project in a subdirectory of a repository gets paths like
`sub/CMakeLists.txt`. A build directory inside the source tree classifies as
`build`: the longest root wins. Each root is matched under every spelling it
is known by (as CMake wrote it and with symlinks resolved).

### Which operations

The run holds one build, the newest in the store unless `--build` names one
(a prefix of its name, `latest`, `latest~N` or `label:<name>`). With it come
the `configure/` of its key, and the newest test run and install of the key
that started after the build started and before the next build of the key
started. A `ctest -N` run lists tests and runs none, so it is passed over.
These things only warn, and the warning goes to `warnings`:

- a warning in the manifest of an operation of the pass, prefixed with the
  operation's id: a file that capture could not copy, tests it could not list,
  or a plain `ninja` or `make` build that brought no step
  ([store-format.md](store-format.md#manifestjson));
- the build's configure was not recorded, which leaves `targets` empty;
- a configure reply that cannot be read, which leaves `targets` empty and
  `source_dir` `None`;
- the key has no `tree.json`, which leaves `build_dir` `None` and `tests`
  empty;
- a test listing that cannot be read, which leaves `tests` empty;
- a content file that cannot be read, which leaves the target `labels` empty;
- a trace file that is not in the store (see [Compile traces](#compile-traces)).

A snippet that cannot be read is not a warning. `analyze` stops, names the
file and writes no report: the store is broken, and the operation has to be
fixed or pruned.

A store with no build gives an empty run: no sessions, no `build_dir` and a
warning. The warning says when the store holds other operations, such as a
configure or a test run. Then the callback works, and the build either never
ran or was a plain `ninja` or `make` run that waits for the next `cmake` or
`ctest` command to deliver it.

### Targets and tests

`targets` comes from the File API reply the configure kept. A target's
`labels` come from the content file the configure snippet names, since the
reply does not carry them. Without a configure, or without a reply in it,
`targets` is empty and `warnings` says so. `tests` comes from the newest
`ctest.json` of the key taken at or before the build: the build's own, else
that of the newest earlier build, else the configure's. A plain `ninja` or
`make` build arrives with a later hook and has no listing of its own. The
configure's listing is the last choice because it was taken before anything
was built, and a test whose program did not exist yet has no command in it
(`docs/cmake-behaviors.md`, row 16).

Interface and imported targets are nodes like the others, so no edge points at
a missing node. An `INTERFACE` library has type `INTERFACE_LIBRARY`, an
imported target has `imported` set and keeps its own type. The edges leaving
such a node are its interface, what a consumer inherits: `links` from
`interfaceLinkLibraries` and `compiles_with` from `interfaceCompileDependencies`.
`links`, `orders` and `compiles_with` carry the call that made them. `depends`
is CMake's own `dependencies` list: what the generator makes a target wait
for, with interface libraries looked through, so `app` linking `iface` that
links `deep` has `depends` on `deep`. Use `depends` for build order and the
other kinds to explain why.

### Compile traces

A compile snippet names a trace file in `traceFile` when the project passes
`-ftime-trace` to a compiler that writes one and the query asks for
`compileTrace`. The callback stores the file in the operation's folder, at
the path `traceFile` gives (see [store-format.md](store-format.md)). The
command's `trace` is the absolute path of that file in the store, and `None`
when the snippet names none. When the snippet names a file that is not in the
folder, `trace` is `None` and the report gets the warning `<command id>: trace
file <name> is not in <operation id>`.

`trace` is the one path in a run that is not rooted: it points into the store
on this machine, not into the build. A plugin opens it directly, and a prune
can remove it, so a plugin that reads it handles a missing file.

## The execution graph

The graph has nodes and edges. Every node and edge has an `ext` and a
`note`. `ext` is plugin output, one key per plugin id, where a plugin writes
only its own key. `note` is free text for a person, `None` by default, set
with `ExecutionGraph.set_note`. longpole never reads either: both are there
for whoever reads the graph. The
graph also keeps which plugin added each node and edge, to remove them when
that plugin fails; a plugin does not see it.

### Nodes

Every node has `id`, `type` and `note`.

| Type | Fields | Meaning |
|------|--------|---------|
| `target` | `target` | A CMake target. `target` is its File API id, the `id` of a node of `targets`. |
| `action` | `kind`, `session`, `commands`, `source`, `language`, `outputs`, `test`, `config`, `passed`, `outcome`, `placement`, `phases` | Something the build did. `kind` is `compile`, `link`, `custom`, `test` or `install`. `commands` lists ids from `commands`, in the order they ran. `passed` is set for a test only. `outcome` is `executed`, `cache_hit` or `failed`; the core gives `failed` when the last command exited non-zero, `executed` otherwise. `placement` is `local` (the default) or `remote`. `phases` is the time spent in `queued`, `running` or `transferring`, each at most once; empty by default. |
| `file` | `path`, `size`, `generated` | A file the build read or wrote. `size` is `None` when no command wrote it. |
| `resource` | `capacity` | A shared capacity an action must get before it starts, such as a job pool or a remote executor. `capacity` is how many actions may hold it at once, or `None` if unknown. Nothing in longpole makes one yet. |
| `<plugin id>.<name>` | `attrs` | A node a plugin invented. `attrs` is free-form. |

A node holds only what its commands measured. Relations are edges. The one
part of a node that changes after it is made is an action's `outcome`,
`placement` and `phases`: `ExecutionGraph.set_action` sets them, for what
the commands alone do not show, such as a cache hit or remote execution.

Commands that wrap other commands make no action: `configure`, `generate`,
`build`, `cmakeBuild`, `cmakeInstall` and `ctest`. They stay in `commands`.
A wrapper would otherwise dominate any longest path. The one exception is
`cmakeInstall`: when the run has no per-script `install` commands, the
`cmakeInstall` command is the install action, because it is all there is.

An action has no weight of its own. Its span is from the earliest start to the
latest end of its commands, and `longpole.graphtypes.action_span` computes it.

### Ids

Ids do not depend on the order things happened in, so they are the same in two
runs of the same build. A path is written `<root>:<path>` because a source
`gen.c` and a build `gen.c` are different files.

| Node | Id |
|------|----|
| target | `target:<File API id>` |
| compile | `compile:<File API id>:<root>:<path of the source>` |
| link | `link:<File API id>` |
| custom command | `custom:<root>:<path>` of its outputs, sorted and joined with `,` |
| test | `test:<name>` |
| install | `install` |
| file | `file:<root>:<path>` |
| resource | `resource:<name>` |
| plugin node | starts with `<type>:` |

Two exceptions. A custom command with no outputs has no stable key; it gets
`custom:#<command id>`, one action per command. A target name the File API does
not know (a run with no configure recorded) stands in for the File API id in
`compile:` and `link:` ids.

### Edges

An edge has `type`, `source`, `target`, `origin`, `reason`, `kind`,
`cause` and `note`. There is at most one edge per `(type, source, target)`. `cause` is
set on a `waited_for` edge only ([Waits](#waits)). `kind` is set on a `reads`
edge only and says how the action read the file:

- `explicit`: an input the build declares. The core sets it for the source of
  a compile, the objects of a link and the program of a test;
- `discovered`: an input the tool found as it ran, such as a header;
- `order_only`: a file the build only orders before the action;
- `tool`: a program the action ran to do its work, such as a code generator.

`origin` says how the edge is known:

- `measured`: read off a command, such as an output a command wrote;
- `matched`: joined from CMake's facts, such as a test whose program is a
  target's artifact;
- `modeled`: derived by a rule about how the build tool schedules work.

`reason` makes the edge checkable:

- `text` is one sentence for a person;
- `facts` is a non-empty list of pointers into the run:
  `command:<id>`, `target:<File API id>`, `target_edge:<index into
  targets.edges>`, `test:<name>`, `session:<kind>`;
- `at` is a backtrace copied from the fact (a target edge, `add_test`), so a
  report can print `CMakeLists.txt:49 target_link_libraries` without a lookup.
  It is empty when the fact has none.

Core edge types:

| Type | Direction | Meaning |
|------|-----------|---------|
| `belongs_to` | action to target | The action builds or tests the target. |
| `writes` | action to file | The action produced the file. |
| `reads` | file to action | The action consumed the file. |
| `artifact_of` | file to target | The file is an artifact of the target. |
| `defined_in` | test action or target to file | The `CMakeLists.txt` that holds the test's `add_test`, or that defines the target. The core makes it for tests only. |
| `waited_for` | waiter to waited-for | The waiter could not start before the other ended. |
| `uses` | action to resource | The action held the resource while it ran. Nothing in longpole makes one yet. |

A plugin's own node and edge types are prefixed with its id, as in
`clang.header`.

### Core plugins

`analyze` runs the plugins matched by `--plugins` (default `core.*`). The
first two core plugins below build the graph: `core.execution_graph` makes the nodes
and the edges of facts from the run, and `core.schedule` adds the waits. The
other six read the graph and write a section of the report, as
[report-format.md](report-format.md) describes. The table is in run order:
every plugin that writes a type runs before every plugin that reads it, and
ties go by id ([plugins.md](plugins.md#order)).

| Plugin | Reads | Writes | Adds |
|--------|-------|--------|------|
| `core.execution_graph` | none | `action`, `target`, `file`, `belongs_to`, `writes`, `reads`, `artifact_of`, `defined_in` | Action nodes; `belongs_to` from each compile and link to its target, measured from the target name in the snippet; `belongs_to` from a custom command to a target, measured when the snippet names the target (`PRE_BUILD`, `PRE_LINK`, `POST_BUILD`), matched when the command makes a generated source the target lists, or an output `<path>` for which the target lists `<path>.rule` (how CMake shows a custom target whose `DEPENDS` has the output); file nodes, and `writes`, `reads` (a compile reads its source) and `artifact_of`, measured; `reads` from the objects a target compiled to its own link, matched; for each test, `defined_in` (the `add_test` line, measured), and `belongs_to` and `reads` when its program is a target's artifact (matched). |
| `core.schedule` | `action`, `file`, `target`, `belongs_to`, `reads`, `writes` | `waited_for` | `waited_for`, modeled. |
| `core.critical_path` | `action`, `target`, `belongs_to`, `waited_for` | `section:core.critical_path` | The longest chain of waits in each session. |
| `core.sizes` | `action`, `file`, `target`, `belongs_to`, `writes` | `section:core.sizes` | The sizes of what the build wrote. |
| `core.summary` | `action`, `target`, `belongs_to` | `section:core.summary` | The totals and the slowest work. |
| `core.tests` | `action`, `target`, `belongs_to`, `defined_in` | `section:core.tests` | How many tests ran, which failed, which were slowest and which never ran. |
| `core.timeline` | `action`, `target`, `belongs_to`, `waited_for` | `section:core.timeline` | Every command with its times, and the waits. |
| `core.utilization` | none | `section:core.utilization` | How many commands ran at once. It reads only the run. |

`core.execution_graph` reads nothing, so no plugin has to run before it. It adds files
and edges only for the actions it made itself, so a plugin that adds actions
of its own has to add their files and edges itself. A `target` is written by
every plugin that asks for the node of a target, because the node is made the
first time a plugin asks for it. `tests/test_plugin_guide.py` checks this table against the
plugins.

No plugin reads a command line. Links between commands come from CMake's own
facts: the target graph, the test listing and the outputs the snippets
recorded. A link that takes objects of another target (an `OBJECT` library,
`$<TARGET_OBJECTS:...>`) is therefore not seen; the File API's
`objectDependencies` could close this gap later.

### Waits

`core.schedule` models Ninja: unlimited cores, a command starts when what it
needs has ended. A longest path over `waited_for` with each action weighted by
`action_span` is a lower bound of the build time. There are three rules. When
several give the same pair, the strongest reason is kept. The rule gives the
wait its `cause`: file gives `data`, target `order`, session `session`
(nothing sets `resource` yet):

1. File: an action that reads a file waits for each action that wrote it. The
   facts are the commands of both edges. The text names actions by what they
   work on, not by id (`compile gen_a.c reads gen_a.c, written by custom
   command gen_a.c`).
2. Target. Ninja orders work by the build order CMake computed, which the
   File API gives as the `depends` target edges, so those edges decide who
   waits. Let D be a target that T is ordered after, directly or through other
   `depends` edges:
   - a compile of T waits for the custom commands of T and of D that make a
     generated source, and for all commands of a utility target. It does not
     wait for build events (`PRE_BUILD`, `PRE_LINK`, `POST_BUILD`), its own
     target's or D's: Ninja runs them inside the link, and a compile is not
     ordered after that;
   - a link of T waits for what D ends with: its links and build events, else
     its compiles and custom commands. A dependency with no actions, such as an
     interface library, adds nothing, because `depends` already names the
     targets behind it;
   - a custom command of T waits for what D ends with, as a link does. This is
     how a generator that needs a tool, or a library linked first, is ordered;
   - a build event of T is ordered by the measured times: one that ended
     before the link started is something the link waits for (`PRE_BUILD`,
     `PRE_LINK`), one that started after the link ended waits for it
     (`POST_BUILD`). The rule proposes only the direction the times allow, so a
     build event never causes a dropped-wait warning.

   The facts are the `target_edge:<index>` of the chain. When a `links`,
   `orders` or `compiles_with` edge joins the two targets, `at` is its
   backtrace and the text names it (`c links b (CMakeLists.txt:49
   target_link_libraries)`). When the dependency exists only as `depends`, the
   text says `CMake orders c after a`.
3. Session: tests of one session that never overlapped ran one after another,
   as `ctest` does without `-j`; each waits for the one before.

The text of every reason uses target names and paths relative to their root,
as in `link liba.dylib reads CMakeFiles/a.dir/gen_a.c.o, written by compile
gen_a.c`, and a build event reads `custom command b.stamp is a build event of
b, run before its link`. Action ids and File API ids are in `facts` and in the
edge's `source` and `target`, not in the text.

A wait is dropped when the measured times rule it out: the waited-for action
ended more than 2 ms after the waiter started. This is how a wait that the
file or target rules propose in the wrong direction goes. Cycles can come only
from bad data; the weakest edge of each is dropped.
Both cases are counted in the plugin's warnings.

A custom target that the build owns through `DEPENDS` is found by its `.rule`
source. CMake 4.3.4 and 4.4.4 list `<output>.rule` next to the output under Ninja
and Unix Makefiles alike. A custom command whose output no target lists, with
or without `.rule`, belongs to nothing, and nothing waits for it.

Not modeled: the `DEPENDS` of a custom command (the snippets give it no
inputs), the link of an executable that Ninja makes a compile wait for (a tool
named by `add_dependencies`), and `DEPENDS` or `FIXTURES_*` of tests. Makefile
generators build a whole target before the next one starts, so they wait for
more than Ninja does (a compile of T also waits for the build events of its
dependencies). The graph models the Ninja waits, which hold under Makefiles
too, and misses the extra ones.

## Warnings and failures

A plugin returns warnings for things that are wrong but not fatal. They go to
that plugin's `warnings` in the report. Examples: a target name the File API
does not know, a file written by two actions, a test that ran without a
listing entry, waits dropped by the time check.

A plugin is `failed` when it raises or reads or writes a type it did not
declare. It also fails when it adds something the graph refuses: a node id
that already exists, an edge without facts, a fact that does not resolve.
Everything it added, every `ext` entry it wrote and its section are removed
before the next plugin runs. The other plugins keep their parts, the report
is still written and the exit code is 1. A plugin is `skipped`, and does not
run, when it reads a type that a failed or skipped plugin writes. If
`core.schedule` fails, for example, `core.critical_path` and `core.timeline`
are skipped, because both read `waited_for`.
[plugins.md](plugins.md#when-a-plugin-fails) gives the whole rule.

Node and edge types of non-core plugins are documented by the plugin; see
[plugins.md](plugins.md) and [plugins/clang.md](plugins/clang.md).
