# Enriched run format, version 2

`longpole enrich` reads a run and writes `runs/<run-id>/enriched.json` next to
it. The file holds everything `run.json` holds, unchanged, and adds the
execution graph. Analyze reads this file and nothing else.
`src/longpole/schemas/enriched.schema.json` is the machine-readable form of
this page. It refers to `run.schema.json` for the carried parts, and the tests
check the writer against both.

## Shape

| Key | Meaning |
|-----|---------|
| `format_version` | `2`. A reader refuses any other number. |
| `run`, `sessions`, `targets`, `tests`, `commands`, `attachments`, `ext` | Carried from `run.json` as they are. See `docs/run-format.md`. |
| `assemble` | `plugins` and `warnings` of the assemble stage, carried from `run.json`. |
| `graph` | `nodes` and `edges`, see below. |
| `plugins` | What each enrich plugin did: `id`, `version`, `status`, `elapsed_ms`, `message`, `warnings`. |
| `warnings` | What enrich noticed, for the report to show. |

The top-level `plugins` and `warnings` belong to the enrich stage. The assemble
stage's own are under `assemble`, so a reader can tell which stage a plugin
failed in.

Objects are closed: the schema rejects unknown keys everywhere except `ext`
and a plugin node's `attrs`. Nodes are listed sorted by `id` and edges by
`(type, source, target)`, so the same graph always gives the same file.

## Nodes

Every node has `id`, `type`, `by` (the plugin that created it) and `ext`
(plugin output, one key per plugin id; a plugin writes only its own).

| Type | Fields | Meaning |
|------|--------|---------|
| `target` | `target` | A CMake target. `target` is its File API id, a key of `targets.nodes`. |
| `action` | `kind`, `session`, `commands`, `source`, `language`, `outputs`, `test`, `config`, `passed` | Something the build did. `kind` is `compile`, `link`, `custom`, `test` or `install`. `commands` lists ids from `commands`, in the order they ran. `passed` is set for a test only. |
| `file` | `path`, `size`, `generated` | A file the build read or wrote. `size` is `null` when no command wrote it. |
| `<plugin id>.<name>` | `attrs` | A node a plugin invented. `attrs` is free-form. |

A node holds only what its commands measured. Relations are edges, so a
plugin never needs to change a node another plugin made.

Commands that wrap other commands make no action: `configure`, `generate`,
`build`, `cmakeBuild`, `cmakeInstall` and `ctest`. They stay in `commands`.
A wrapper would otherwise dominate any longest path. The one exception is
`cmakeInstall`: when the run has no per-script `install` commands, the
`cmakeInstall` command is the install action, because it is all there is.

An action has no weight of its own. Its span is from the earliest start to the
latest end of its commands, and `longpole.enriched.action_span` computes it.

## Ids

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
| plugin node | starts with `<type>:` |

Two exceptions. A custom command with no outputs has no stable key; it gets
`custom:#<command id>`, one action per command. A target name the File API does
not know (a run with no configure capture) stands in for the File API id in
`compile:` and `link:` ids.

## Edges

An edge has `type`, `source`, `target`, `origin`, `reason`, `by` and `ext`.
There is at most one edge per `(type, source, target)`.

`origin` says how the edge is known:

- `measured`: read off a command, such as an output a command wrote;
- `matched`: joined from CMake's facts, such as a test whose program is a
  target's artifact;
- `modeled`: derived by a rule about how the build tool schedules work.

`reason` makes the edge checkable:

- `text` is one sentence for a person;
- `facts` is a non-empty list of pointers into the carried data:
  `command:<id>`, `target:<File API id>`, `target_edge:<index into
  targets.edges>`, `test:<name>`, `session:<kind>`, `attachment:<id>`;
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
| `defined_in` | test action to file | The `CMakeLists.txt` that holds its `add_test`. |
| `waited_for` | waiter to waited-for | The waiter could not start before the other ended. |

A plugin's own node and edge types are prefixed with its id, as in
`clang.header`.

## Core plugins

`longpole enrich` runs the plugins matched by `--plugins` (default `core.*`).
Each core plugin adds one kind of fact, and each edge names its plugin in `by`.
The run order follows `requires`.

| Plugin | Requires | Adds |
|--------|----------|------|
| `core.actions` | `core.cmake` | Action nodes, and `belongs_to` from each compile and link to its target, measured from the target name in the snippet. |
| `core.files` | `core.actions` | `writes`, `reads` (a compile reads its source) and `artifact_of`, all measured. |
| `core.link_inputs` | `core.files` | `reads` from the objects a target compiled to its own link, matched. |
| `core.custom` | `core.files` | `belongs_to` from a custom command to a target: measured when the snippet names the target (`PRE_BUILD`, `PRE_LINK`, `POST_BUILD`), matched when the command makes a generated source the target lists, or an output `<path>` for which the target lists `<path>.rule` (how CMake shows a custom target whose `DEPENDS` has the output). |
| `core.tests` | `core.actions` | `defined_in` (the `add_test` line, measured); `belongs_to` and `reads` when the test's program is a target's artifact (matched). |
| `core.schedule` | all of the above | `waited_for`, modeled. |

No plugin reads a command line. Links between commands come from CMake's own
facts: the target graph, the test listing and the outputs the snippets
recorded. A link that takes objects of another target (an `OBJECT` library,
`$<TARGET_OBJECTS:...>`) is therefore not seen; the File API's
`objectDependencies` could close this gap later.

## Waits

`core.schedule` models Ninja: unlimited cores, a command starts when what it
needs has ended. A longest path over `waited_for` with each action weighted by
`action_span` is a lower bound of the build time. There are three rules. When
several give the same pair, the strongest reason is kept:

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

The text of every reason uses target names and paths relative to their root,
as in `link liba.dylib reads CMakeFiles/a.dir/gen_a.c.o, written by compile
gen_a.c`, and a build event reads `custom command b.stamp is a build event of
b, run before its link`. Action ids and File API ids are in `facts` and in the
edge's `source` and `target`, not in the text.
3. Session: tests of one session that never overlapped ran one after another,
   as `ctest` does without `-j`; each waits for the one before.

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
that plugin's `warnings`. Examples: a target name the File API does not know,
a file written by two actions, a test that ran without a listing entry, waits
dropped by the time check.

A plugin that raises, or adds something the builder refuses (an unprefixed
node type, an edge without facts, a fact that does not resolve), is `failed`.
Everything it added and every `ext` entry it wrote is removed, the other
plugins keep their parts, the file is still written and the exit code is 1. A
plugin is `skipped` when a plugin it requires failed in this stage, or, for a
required plugin without an enrich hook, when `run.json` does not record it as
`ok`.

Node and edge types of non-core plugins are documented by the plugin; see
[plugins.md](plugins.md) and [plugins/clang.md](plugins/clang.md).
