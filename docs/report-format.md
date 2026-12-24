# Report format, version 1

`longpole analyze` reads a build and the operations that belong with it from
the store and writes one report per build:
`<store>/<configure key>/reports/<build>/report.json`, where `<build>` is the
build's folder name. Analyzing the build again replaces the file. Export reads
this file and nothing else, so a section carries everything a renderer needs.
`src/longpole/schemas/report.schema.json` is the machine-readable form of this
page, and the tests check the writer against it.

A store with no build still gets a report, so `analyze` then `export` works in
a CI job that recorded nothing. It lies at `<store>/reports/no-build/report.json`.
Its warnings and the hints of `core.summary` say why it is empty. `export` reads
it while the store has no build. Once a build is recorded, `latest` names that
build and the file is left alone.

## Shape

| Key | Meaning |
|-----|---------|
| `format_version` | `1`. A reader refuses any other number. |
| `header` | The build the report describes; see below. Carried so an exporter can name the build and resolve paths even when the summary section is missing. |
| `sections` | The core sections, keyed by id: `core.summary`, `core.critical_path` and the others below. Plugins write no sections. |
| `plugins` | One status per selected plugin with the enrich hook, saying how it ended; see below. |
| `warnings` | What `analyze` noticed while reading the build from the store, such as a configure that was not recorded, and the manifest warnings of the operations it read, each after the operation's id. Then the warnings of the core: those of building the graph after `graph: `, those of the schedule after `schedule: `. The terminal and Markdown exports show one line for each. A plugin's own warnings are in its status. |

The `header` has these keys:

| Key | Meaning |
|-----|---------|
| `build` | The build's folder name, its UTC start such as `2026-12-20_19-46-45.103`; `null` when the store has no build. |
| `key` | The configure key the build lies under, or `null`. |
| `tree` | `build_dir`, `cmake_version` and `generator` of the key, from its `tree.json`; `null` when unknown. |
| `source_dir` | The top source directory from the configure's File API reply, or `null` without a configure. |
| `source_root` | What `source` paths are relative to: `--repo-root` if given, else `source_dir`. |
| `labels` | The labels of the operations the report was made from. |
| `tool_version` | The longpole version that wrote the report. |

The envelope is closed: the schema rejects unknown keys.

`plugins` lists the statuses in id order, the order the plugins ran in. It is
empty when no plugin was selected, as by default. A status has these keys:

- `id` and `version` of the plugin;
- `status`: `ok` or `failed`;
- `elapsed_ms`: how long its hook ran;
- `message`: the error of a plugin that failed, else `null`;
- `warnings`: the warnings the plugin returned.

The core always runs and is not in this list. If a core step fails, `analyze`
stops with an error and writes no report. A plugin that failed has status
`failed`, and the sections are what they would be without it
([plugins.md](plugins.md#when-a-plugin-fails)). Export does not check
exporters against this list. The text formats show a line for each plugin
that did not end `ok`.

A plugin adds to the graph and writes no section
([plugins.md](plugins.md#what-a-plugin-writes)). What it adds shows up in
the core sections, such as a wait it causes on the critical path.

## Sections

A section is `{"version": <integer>, "data": <JSON>}`. Sections are written
sorted by id, so the same findings always give the same file. The terminal
and Markdown exports show them in another order: the core sections first, as
`core.summary`, `core.critical_path`, `core.utilization`, `core.sizes`,
`core.tests` and `core.timeline`, then any other section by id.

`version` is the format version of that section's `data`, declared by the
core step that writes it. It is not the longpole version. A renderer draws a
section its own way only when it knows the version. Any other section is shown
as a generic tree of its `data`. Each section's shape is documented below.

Paths inside a section are rooted: a root (`source`, `build` or `external`)
and a path under it. They are joined with the roots in `header` only when
shown.

## Versioning

`format_version` changes when the envelope changes in a way an old reader would
misread. A new key is such a change, because the envelope is closed. A section's
`version` changes on its own, so one section can move on without the others.
A reader of this version refuses a file with another `format_version` and says
which number it found.

`report.schema.json` describes the section versions the core writes now
(each core section is pinned at 1). When a core section's version changes, the
schema changes with it.

## `core.summary`

Version 1. The numbers to read first, and what to fix when the run is incomplete.

| Key | Meaning |
|-----|---------|
| `sessions` | One entry per session, in pipeline order: `kind`, `operation` (its id in the store, such as `<key>/build/<op time>`), `started_at` (UTC, ISO 8601), `span_ms` (first start to last end, wrapper commands included), `busy_ms` (leaf commands added up), `command_count`, `failed_count` (leaf commands only). The CMake version and the generator are in the header's `tree`. |
| `phases` | Leaf commands of every session by role: `role`, `count`, `total_ms`. Wrapper roles (`build`, `cmakeBuild`, `cmakeInstall`, `ctest`) are left out, since they enclose the other commands. |
| `slowest_sources` | Translation units by compile time, longest first. Each entry has `name`, `path` (a rooted path), `total_ms`, `count` (commands), `detail` (languages). |
| `slowest_targets` | Targets by the commands of all their build actions, custom commands included, with `detail` such as `1 custom, 1 compile, 1 link`. `path` is `null`. Tests are not counted; `core.tests` has them. |
| `slowest_custom` | Custom commands, named by their outputs, with `detail` `passed` or `failed (exit N)`. |
| `hints` | Sentences about what is missing: no build recorded in the store, or a build without its configure. |

Each table holds at most `--top` rows.

## `core.critical_path`

Version 1. The longest chain of actions that waited for each other, with the
reason for every wait. With any number of cores a session cannot end before its
chain does. The chain follows the `waited_for` edges of the graph
([graph.md](graph.md)).

| Key | Meaning |
|-----|---------|
| `chains` | One chain per session that ran actions (build, test, install), in pipeline order. A wait never crosses sessions, since a later session always finds the earlier one finished. |
| `unavailable` | A sentence about why `chains` is empty, or `null`. A build with no target graph points to the hints of `core.summary`. |
| `unattributed` | Custom commands that belong to no target, longest first, at most `--top`. Each has `action`, `name` (outputs, or the command line) and `duration_ms`. Their waits may be missing from the chains. |

A chain has `session`, `lower_bound_ms`, `span_ms`, `sum_ms` and `links`:

- `lower_bound_ms` is the weight of the chain: the least time the session could take.
- `span_ms` is what the session took, wrapper commands included. The modeled waits
  may overlap the measured times by up to 2 ms each, so the bound can exceed the
  span by up to 2 ms per link. It is not clamped.
- `sum_ms` adds up the durations of every command of every link.

A link has these keys:

| Key | Meaning |
|-----|---------|
| `action`, `kind` | Id and kind of the action: `compile`, `link`, `custom`, `test` or `install`. |
| `target` | Name of the target the action belongs to, or `null`. |
| `name`, `path` | A source path, the output files or a test name, and a rooted path to show in full (`null` when there is none). |
| `weight_ms` | The action's span: first command's start to last command's end. It is what the chain adds up. |
| `sum_ms` | The durations of its commands added up. It differs from `weight_ms` when commands overlap or leave gaps, as `ar` followed by `ranlib` can. |
| `model_start_ms` | Start on the chain's own clock: the first link at 0, every other where the one before ends. |
| `start_ms`, `end_ms` | Measured start and end, epoch milliseconds. |
| `waited` | Why the link waited for the one before it, as the `reason` of the edge (`text`, `facts`, `at`); `null` for the first link. `at` holds the `CMakeLists.txt` frames, so a renderer can print the line without a lookup. |

A tie between equal chains goes to the larger action id, so the same run always
gives the same chain.

## `core.utilization`

Version 1. How many commands ran at once, to tell a build that waits on its
dependencies from one that waits on hardware. It reads only the run.

`sessions` has one entry for each session that ran leaf commands, in pipeline
order. The configure session has none: CMake's configure step is serial, and
advice about cores would mislead. Wrapper commands enclose the others and a
command with no measurable duration takes no time, so both are left out.

| Key | Meaning |
|-----|---------|
| `kind` | Kind of the session. |
| `cpu_count` | Logical cores of the machine, `logical_cpus` of the session's host; `null` when CMake did not report them. |
| `peak_parallelism` | Most leaf commands running at one moment. |
| `average_parallelism` | Commands running on average, weighted by time, over the moments when at least one ran. |
| `active_ms` | Time with at least one command running. |
| `idle_ms` | Time between the first start and the last end with nothing running: the build tool deciding what to do next, or waiting on something that is not a measured command. |
| `tail_ms` | Part of `active_ms` with exactly one command running. A long tail is a dependency chain the build could not parallelise. |
| `recommendation` | One or two sentences with these numbers in them. |

A command that starts the moment another ends does not overlap it.

## `core.sizes`

Version 1. The sizes of what the build wrote. It reads the file nodes and the
`writes` edges, which come from the graph.

Every file with a recorded size and a writing action is one artifact. A file
that several commands wrote, as `ar` and `ranlib` write a static library, counts
once at the size the last command left it at. The writing action gives the kind:
a compile writes an `object`, a custom command a `generated` file, a link what
its target is (`executable` or `library`, by the File API's target type; a link
with no target goes by the file extension), and any other action `generated`.

| Key | Meaning |
|-----|---------|
| `total_bytes` | Every artifact added up. |
| `by_kind` | `kind`, `count`, `total_bytes`, in the order executable, library, object, generated; only kinds present. |
| `by_target` | `target`, `count`, `total_bytes`, largest first, objects included. A generator that belongs to no target is charged to none. |
| `largest` | The biggest artifacts, largest first: `path` (a rooted path), `size_bytes`, `kind`, `target` (`null` when none). |

`by_target` and `largest` hold at most `--top` rows. `total_bytes` and `by_kind`
cover every artifact.

## `core.tests`

Version 1. The tests that ran and how they went. The core writes this
section from the test actions and the edges the graph gave them.

| Key | Meaning |
|-----|---------|
| `count` | Tests that ran. |
| `failed` | Tests whose last run did not exit with 0. |
| `total_ms` | Every run of every test added up. |
| `slowest` | Tests by total time, longest first. |
| `failures` | The failed tests, slowest first. |
| `not_run` | Names of tests in the listing that no session ran. Empty when the run has no test session. |

A test has `name`, `target` (the target whose program it runs, or `null`),
`defined_at` (the `add_test` frame with `file`, `line` and `command`, or `null`),
`runs` (more than 1 with `--repeat`), `total_ms`, `passed` (the last run; `null`
if its status is unknown) and `result` (the last run's exit status). `slowest`,
`failures` and `not_run` hold at most `--top` rows.

## `core.timeline`

Version 1. Every command with its times, the actions they group into, and the
waits between actions, so an export that draws a timeline needs nothing else.
It reads the `waited_for` edges of the schedule.

| Key | Meaning |
|-----|---------|
| `targets` | Names of the targets that are not imported. |
| `sessions` | One entry per session, in pipeline order. |

A session has `kind`, `start_ms` and three lists:

- `commands`: every command of the session, wrappers included, ordered by start.
  Each has `id`, `role`, `start_ms`, `duration_ms`, `result`, `argv`, `outputs`
  (`path` and `size`) and `metrics` (or `null`).
- `actions`: `id`, `kind`, `target`, `name` (named as in `core.critical_path`)
  and `commands` (ids, in the order they ran).
- `waits`: `waiter`, `waited` and `reason` (the sentence of the edge). The
  waiter belongs to this session. The action it waited for may belong to an
  earlier one.

The report is large for a big build: it carries `argv` of every command.
