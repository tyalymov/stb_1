# The run and the execution graph

`longpole analyze` reads one build and the operations that belong with it from
the store into a run. The core builds the execution graph over the run, the
selected plugins add to the graph, and the core analyses it and writes the
report. All of this happens in memory: nothing but the report is written to
disk. This page describes the run and the graph, which is also what a plugin
sees. The Python types are in `longpole.run` (the run) and
`longpole.graphtypes` (the graph); how a plugin reaches them is in
[plugins.md](plugins.md).

## Stages

| Stage | Code | What it does |
|-------|------|--------------|
| capture | `longpole capture` | CMake runs it at every instrumentation hook. It stores the snippets, the compile traces, the File API reply and the test listing ([store-format.md](store-format.md)). |
| graph | `longpole.records`, `longpole.core.graph` | `analyze` reads a run from the store, and the core turns its facts into the graph of actions, targets and files ([Core steps](#core-steps)). |
| enrich | the `enrich` hook of each plugin | Each plugin chosen with `--plugins` adds nodes, edges and attributes of the model ([plugins.md](plugins.md#enrich)). The default chooses none. |
| analyze | `longpole.core.analysis` | The core adds the waits ([Waits](#waits)) and computes the sections of the report. |
| report | `longpole.report` | `analyze` stores the report as `report.json` in the store and prints it ([report-format.md](report-format.md)). |
| export | `longpole export` | The built-in exporters draw a stored report for a terminal, as Markdown or as a Perfetto trace. They read the report only. The `export` hook of a plugin you add cannot draw a section or write the document yet ([plugins.md](plugins.md#export)). |

The core runs every time, in a fixed order, and `--plugins` cannot leave a
part of it out. In `analyze`, plugins run in the enrich stage only, between
the graph and the analysis. In what order they run and what each one sees is
in [plugins.md](plugins.md#enrich).

## The run

| Field | Meaning |
|-------|---------|
| `header` | The `BuildHeader` the report gets too: `build` (the build's operation name), `key`, `tree` (`build_dir`, `cmake_version`, `generator`), `source_dir`, `source_root`, `labels` (union of the operations' labels), `tool_version`; `build_dir` and `absolute(path)` read it. `build`, `key` and `tree` are `None` for a store without a build; `source_dir` is also `None` without a configure. |
| `roots` | The `PathRoots` of the run: every way the source root and the build directory were written (as CMake wrote them and resolved through symlinks), so that plugins classify paths by text: a plugin roots many paths, such as every header of every compile trace, and looking each one up would ask the file system every time. |
| `sessions` | One per operation of the pass, in pipeline order (configure, build, test, install): `kind`, `operation` (its id in the store, such as `<key>/build/<op time>`), `start_ms`, `duration_ms`, `host` (from the manifest's `host`, `None` without it; `logical_cpus` is the machine's core count), `warnings` and `labels` (what capture stored in the manifest). The time is the span of the session's commands. |
| `targets` | `nodes` (`id`, `name`, `type`, `imported`, `labels`, `defined_at`, `artifacts`, `sources`) and `edges` (`kind`, `target`, `dependency`, `fragment`, `backtrace`). Edge kinds: `links`, `orders`, `compiles_with`, `depends`. An edge whose `dependency` is `None` carries a `fragment` instead: a link item that is no target, such as `-lm`. |
| `commands` | One per snippet: `id` (`<session>:<n>`, numbered in the order the commands started), `session`, `role`, `command_line`, `argv`, `working_dir`, `result`, `start_ms`, `duration_ms`, `outputs`, `target`, `source`, `language`, `config`, `test_name`, `metrics`, `host_load`, `extra`, `trace`. `extra` holds the snippet fields that have no field of their own: `stdout`, `stderr`, `targetLabels`, `cmakeContent`, `traceFile` and whatever a newer CMake adds. `target` is the target name as the snippet gives it, `None` for a custom command that belongs to no target; commands are tied to targets by that name, and custom commands through their `outputs`. `command_line` is the line as CMake wrote it. CMake does not shell-quote it, so `argv`, a split of it, is a guess meant for display; read `command_line` for facts. `trace` is the command's compile trace in the store; see [Compile traces](#compile-traces). |
| `tests` | The test listing: `name`, `config`, `argv`, `program`, `working_dir`, `defined_at`, `properties`. |
| `warnings` | What reading the store turned up, for the report to show. The warnings capture stored are in `sessions`. |

Times are integer milliseconds since the Unix epoch.

### Paths

A run holds no path as written on the capture machine. A path is a
`RootedPath(root, path)`:

- `source` and `build`: `path` is POSIX and relative to the source root or the
  build directory, and `.` for the root itself.
- `external`: anything in neither tree, such as a system header. `path` is
  absolute. In the paths of the run it is resolved through symlinks
  (`realpath`), so it is the file's real location on the capture machine. A
  path that a plugin roots with `run.roots` in `analyze` is normalized but
  not resolved, because those roots never ask the file system.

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

The graph has nodes and edges of the types below, and no others: a plugin
adds nodes and edges of these types only. Every node and edge has an `ext`
and a `note`. `ext` holds the data of plugins, one entry per plugin id
([plugins.md](plugins.md#ext)). `note` is free text for a person, `None` by
default, and longpole never reads it.

### Nodes

Every node has `id`, `type` and `note`.

| Type | Fields | Meaning |
|------|--------|---------|
| `target` | `target` | A CMake target. `target` is its File API id, the `id` of a node of `targets`. |
| `action` | `kind`, `session`, `commands`, `source`, `language`, `outputs`, `test`, `config`, `passed`, `outcome`, `placement`, `phases` | Something the build did: one or more commands that belong together. |
| `file` | `path`, `size`, `generated` | A file the build read or wrote. `size` is `None` when no command wrote it. `generated` says whether the build makes it. |
| `resource` | `capacity` | A shared capacity an action must get before it starts, such as a job pool or a remote executor. `capacity` is how many actions may hold it at once, or `None` if unknown. Nothing in longpole makes one yet. |

Some of the fields of an action in detail:

- `kind`: `compile`, `link`, `custom`, `test` or `install`.
- `commands`: ids from `commands`, in the order they ran.
- `passed`: set for a test only.
- `outcome`: `executed`, `cache_hit` or `failed`. The core gives `failed` when
  the last command exited non-zero, `executed` otherwise.
- `placement`: `local` (the default) or `remote`.
- `phases`: the time spent in `queued`, `running` or `transferring`, each at
  most once; empty by default.

An action node holds only what its commands measured. Relations are edges.
After a node is made, a plugin can change two things on it besides its own
`ext` entry ([plugins.md](plugins.md#what-a-plugin-writes)). With `set_action` it sets an
action's `outcome`, `placement` and `phases`, for what the commands alone do
not show, such as a cache hit or remote execution. With `set_note` it sets the
`note` of any node or edge.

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

Two exceptions. A custom command with no outputs has no stable key; it gets
`custom:#<command id>`, one action per command. A target name the File API does
not know (a run with no configure recorded) stands in for the File API id in
`compile:` and `link:` ids.

### Edges

An edge has `type`, `source`, `target`, `origin`, `reason`, `kind`,
`cause` and `note`. There is at most one edge per `(type, source, target)`.
`kind` is set on a `reads` edge only and says how the action read the file:

- `explicit`: an input the build declares. The core sets it for the source of
  a compile, the objects of a link and the program of a test;
- `discovered`: an input the tool found as it ran, such as a header. The
  `clang` plugin sets it for the headers in a compile's trace
  ([plugins/clang.md](plugins/clang.md));
- `order_only`: a file the build only orders before the action;
- `tool`: a program the action ran to do its work, such as a code generator.

`cause` is set on a `waited_for` edge only and says why the waiter waited
([Waits](#waits)):

- `data`: it read a file the other action wrote (the file rule);
- `order`: the build tool ordered it after the other action (the target rule);
- `session`: it ran after the other action in one session, as tests do
  without `-j` (the session rule);
- `resource`: both needed one resource. Nothing sets it yet.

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

The edge types:

| Type | Direction | Meaning |
|------|-----------|---------|
| `belongs_to` | action to target | The action builds or tests the target. |
| `writes` | action to file | The action produced the file. |
| `reads` | file to action | The action consumed the file. |
| `artifact_of` | file to target | The file is an artifact of the target. |
| `defined_in` | action or target to file | The `CMakeLists.txt` that holds the test's `add_test`, or that defines the target. The core makes it for tests; for a target, nothing makes it yet. |
| `waited_for` | action to action | The waiter, at the source, could not start before the action it waited for ended. Only the core's schedule makes it. |
| `uses` | action to resource | The action held the resource while it ran. Nothing in longpole makes one yet. |

The graph refuses an edge whose ends have other types than the table gives.

### Core steps

The core is plain code in `longpole.core`, and `analyze` calls its steps in a
fixed order. Each step gets the graph itself. The graph steps run first and
build the graph from the run (`longpole.core.graph`):

| Step | Adds |
|------|------|
| `actions` | Action nodes, and `belongs_to` from each compile and link to its target, measured from the target name in the snippet. Sets `outcome`. |
| `custom` | `belongs_to` from a custom command to a target, measured or matched (see below). |
| `files` | File nodes, with `writes`, `reads` of kind `explicit` from a source to its compile, and `artifact_of`, all measured. |
| `link_inputs` | `reads` of kind `explicit` from the objects a target compiled to its own link, matched. |
| `tests` | For each test, `defined_in` to its `add_test` line, measured, and `belongs_to` and a `reads` of kind `explicit` when its program is a target's artifact, matched. |

`custom` ties a custom command to a target in one of three ways:

- measured, when the snippet names the target, as for a build event
  (`PRE_BUILD`, `PRE_LINK`, `POST_BUILD`);
- matched, when the command makes a generated source that the target lists;
- matched, when the command makes an output `<path>` and the target lists
  `<path>.rule`. This is how CMake shows a custom target whose `DEPENDS` has
  the output.

Then the plugins run ([Stages](#stages)). Then the analysis steps run
(`longpole.core.analysis`). The schedule adds the waits, and each other step
reads the graph and writes one section of the report, as
[report-format.md](report-format.md) describes:

| Step | Writes |
|------|--------|
| `schedule` | `waited_for` edges, modeled ([Waits](#waits)). |
| `critical_path` | Section `core.critical_path`: the longest chain of waits in each session. |
| `summary` | Section `core.summary`: the totals and the slowest work. |
| `sizes` | Section `core.sizes`: the sizes of what the build wrote. |
| `tests` | Section `core.tests`: how many tests ran, which failed, which were slowest and which never ran. |
| `timeline` | Section `core.timeline`: every command with its times, and the waits. |
| `utilization` | Section `core.utilization`: how many commands ran at once. It reads only the run. |

The graph steps add files and edges only for the actions they made, so a
plugin that adds actions of its own has to add their files and edges itself.
The node of a target is made the first time a step or a plugin asks for it.

No core step joins commands by their command lines. Links between commands
come from CMake's own facts: the target graph, the test listing and the
outputs the snippets recorded. A link that takes objects of another target
(an `OBJECT` library, `$<TARGET_OBJECTS:...>`) is therefore not seen; the File
API's `objectDependencies` could close this gap later.

### Waits

The schedule models Ninja: unlimited cores, a command starts when what it
needs has ended. A longest path over `waited_for` with each action weighted by
`action_span` is a lower bound of the build time. There are three rules,
listed strongest first. When several give the same pair, the strongest
reason is kept. Each rule gives its waits a `cause` ([Edges](#edges)):

1. File: an action that reads a file waits for each action that wrote it. The
   facts are the commands of both edges. The text names actions by what they
   work on, not by id (`compile gen_a.c reads gen_a.c, written by custom
   command gen_a.c`). The rule takes every `reads` edge, of any kind and from
   the core or a plugin. So with the `clang` plugin, a compile that included a
   generated header waits for the command that wrote it:
   `compile main.c reads version.h, written by custom command version.h`.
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
file or target rules propose in the wrong direction goes. Cycles can come
only from bad data; the weakest edge of each is dropped. Both cases give a
warning of the schedule, such as `2 target waits dropped: the measured times
rule them out`.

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

The graph steps and the schedule warn about things that are wrong but not
fatal. Examples are a target name the File API does not know, a file that
two actions write, a test missing from the listing, and dropped waits. Their
warnings go to the report's `warnings`, after those of the run, and are also
logged. Each starts with the part of the core that gave it:
`graph: test app_runs ran but is not in the test listing`,
`schedule: 2 file waits dropped: the measured times rule them out`.

An error in a core step is a bug of longpole. `analyze` stops, logs the error,
writes no report and exits with 1.

A plugin returns its own warnings from `enrich`, and they go to its entry in
the report's `plugins`. A plugin that fails leaves nothing in the graph
([plugins.md](plugins.md#when-a-plugin-fails)).
