# Enriched run format, version 1

`longpole enrich` reads a run and writes `runs/<run-id>/enriched.json` next to
it. The file holds everything `run.json` holds, unchanged, and adds the
execution graph. Analyze reads this file and nothing else.
`src/longpole/schemas/enriched.schema.json` is the machine-readable form of
this page. It refers to `run.schema.json` for the carried parts, and the tests
check the writer against both.

## Shape

| Key | Meaning |
|-----|---------|
| `format_version` | `1`. A reader refuses any other number. |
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
A wrapper would otherwise dominate any longest path.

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
