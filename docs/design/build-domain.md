# Plan: a build domain model, and plugins that fill it

Status: agreed in review on 2026-12-23, not implemented yet. The rest of `docs/`
describes the code as it is; this file describes where it goes next.

## Why

Today every part of the analysis is a plugin: the graph, the wait model, the
critical path and each report section. The plugins declare what data types they
read and write, and an engine orders them by that data, refuses cycles and
skips the readers of a plugin that failed. The core plugins are always needed,
though, and their order never changes. The engine exists for them, and most
gaps found in review lived in it.

Plugins are worth having for one thing: sources of data that a build may or may
not have. A compiler that writes traces (Clang's `-ftime-trace`), a compiler
cache (ccache, sccache), distributed or remote execution (distcc, icecream,
remote build execution). Such a plugin knows its source; the core knows the
build. If the core defines the terms of a C++ build and a plugin writes its
facts in those terms, the analysis uses them without knowing the plugin.

## Stages

```
capture      CMake calls longpole; snippets, File API, test listing go to the store
graph        core: the run's facts become the execution graph
enrich       plugins: add facts to the graph in the terms of the domain model
analyze      core: waits, critical path, report sections
report       report.json
export       report to a format (open question, see the end)
```

The order is fixed in code. `graph` and `analyze` are two different stages:
the first turns records into a graph, the second draws conclusions from a
graph. Plugins run between them, so everything they add counts in the
analysis. There are no `reads`/`writes` declarations, no ordering by data and
no cycles. `--plugins` selects which plugins run.

## The domain model

The model describes a C++ build, not one build system. It knows that a cache or
remote execution exists, not which product provides it. Each term below says
where it comes from, so that a plugin author can map a source to it.

### Nodes

| Node | What it is | Seen as |
|------|------------|---------|
| `action` | One thing the build did: a compile, a link, a custom command, a test, an install. One or more commands. | Make recipe, Ninja edge, Bazel/Buck2 action |
| `file` | A file of the build. Its role (source, intermediate, artifact) follows from its edges, not from a type. | Make/Ninja target file, Bazel artifact |
| `target` | A unit the project declares: a library, a program, a custom target. | CMake target, Bazel/Buck2 rule target, Make phony group |
| `resource` | Shared capacity an action has to get before it runs: a pool of jobs, a slot on a remote executor. | Ninja `pool`, `-j`, distcc/icecream slots, remote executor |

### Action attributes

| Attribute | Values | Seen as |
|-----------|--------|---------|
| `kind` | `compile`, `link`, `custom`, `test`, `install` | as today |
| `outcome` | `executed`, `cache_hit`, `failed` | ccache/sccache hit, Bazel action and remote cache hit |
| `placement` | `local`, `remote` | distcc, icecream, remote build execution |
| `phases` | time spent `queued`, `running`, `transferring` (any subset) | remote execution queue, upload and download |

An action that the build tool found up to date did not run, left no record and
is not in the graph. A plugin that can count such actions (Ninja's log, for
example) reports the count in its own section.

### Edges

| Edge | Direction | Meaning | Seen as |
|------|-----------|---------|---------|
| `belongs_to` | action to target | The action builds or tests the target. | as today |
| `writes` | action to file | The action produced the file. | outputs |
| `reads` | file to action | The action consumed the file. `kind` says how it is known: `explicit` (named as an input), `discovered` (found while running: headers from a depfile or a trace), `order_only` (must exist first, a change does not rerun the action), `tool` (the compiler or generator itself). | Make prerequisites, Ninja explicit, implicit (`depfile`) and order-only inputs, Bazel inputs and tools |
| `artifact_of` | file to target | The file is what the target is built for. | as today |
| `defined_in` | action or target to file | The line of the build files that declared it. | CMake backtraces, Bazel rule location |
| `uses` | action to resource | The action held the resource while it ran. | Ninja pool, remote slot |
| `waited_for` | waiter to waited-for | The waiter could not start before the other ended. `cause` says why: `data` (it reads what the other wrote), `order` (the build tool orders them), `resource` (both need the same resource), `session` (one ran after the other, as tests do). | the wait model of `analyze` |

Today `reads` has no `kind`, and the wait model orders a compile after a
generated header through the target, because no fact says which header it
includes. With `discovered` reads from Clang's trace, the wait follows the
file.

### Note and ext

Every node and edge may carry:

- `note`: free text for a person or an agent;
- `ext`: data of one plugin, under the plugin's id, in any shape.

longpole never reads either. It keeps them and writes them to the report as
they are, so a client with an unusual workflow can carry its own data through.
Everything the analysis uses is a typed field of the model.

### Origin

Every edge keeps its `origin` (`measured`, `matched`, `modeled`) and a reason
with the facts behind it, as today. An edge a plugin adds is `measured` or
`matched` like any other, and the graph keeps which plugin added it.

## What a plugin does

A plugin runs in the `enrich` stage. It reads the run and the graph, and it
may:

- add nodes and edges of the model, such as `discovered` reads of headers;
- set action attributes, such as `outcome` and `placement`;
- write `note` and `ext`;
- write its own report section.

A plugin that fails adds nothing: what it added is removed, and the other
plugins and the analysis run as if it had not been selected.

Plugins planned now: `clang` (headers as `discovered` reads, compile phases in
`ext`, its section). Later: compiler caches (`outcome`), distributed and remote
execution (`placement`, `phases`, `uses`). GCC has no trace file like Clang's;
`-ftime-report` prints to standard error, which the snippets do not keep, so a
GCC plugin needs a source first.

## Changes to the code

1. The core is code, not plugins: `analyze` runs the graph stage, the
   plugins, then the analysis in a fixed order. The engine's ordering by
   `reads`/`writes`, the cycle checks and the transitive skipping go.
2. The model gains `reads.kind`, `waited_for.cause`, `outcome`, `placement`,
   `phases`, `resource` and `uses`, and `note` on every node and edge. The
   graph stage fills what CMake records; the rest waits for its plugin.
3. `clang` writes headers as `file` nodes with `discovered` reads instead of
   `clang.header` nodes and `clang.includes` edges, and the wait model uses
   them.
4. Docs, report format and tests follow. Every format stays at version 1
   until the first release.

## Open questions

- **Export.** Where drawing a section belongs: in the module that writes the
  section, or in a module per format (`core.terminal`, `core.markdown`, as
  today). A format such as Perfetto or OpenTelemetry is one document and
  cannot hold everything the same way, so some data needs its own conversion.
  Decide after the model is settled.
- **Plugin types.** Whether a plugin may still add node and edge types of its
  own, or only the model's.
- **Plugins after the analysis.** A plugin that wants to read the critical
  path (which compiles on it missed the cache) needs a hook after `analyze`.
  Add it when such a plugin exists.
