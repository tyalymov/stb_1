# Run format, version 2

A run is what `longpole assemble` makes out of one pass over a build tree: a
build and the operations of the store that belong with it
(`docs/store-format.md`). It is one file, `runs/<run-id>/run.json`, and every
later stage reads only that. The operations stay as they are; a run points into
them and copies nothing.
`src/longpole/schemas/run.schema.json` is the machine-readable form of this
page, and the tests check the writer against it.

Run ids are `YYYYMMDDTHHMMSS.mmmZ-xxxxxx`: the UTC time `assemble` ran, to the
millisecond, and six random hex digits.

## Shape

| Key | Meaning |
|-----|---------|
| `format_version` | `2`. A reader refuses any other number. |
| `run` | `id`, `labels` (union of the operations' labels), `tool_version`, `build_dir`, `source_dir`, `source_root`, `source_spellings`, `build_spellings`. The three directories are `null` for a run without a build; `source_dir` is also `null` without a configure. The two spellings lists hold every way the source root and the build directory were written at assemble (as CMake wrote them and resolved through symlinks), so that enrich classifies paths by text and gives the same ids when a symlink is gone. They are optional; a run without them is read with the resolved directories only. |
| `sessions` | One per operation of the pass, in pipeline order (configure, build, test, install): `kind`, `capture` (the operation's id in the store, such as `<key>/build/<op time>`), `hook`, `data_version`, `start_ms`, `duration_ms`, `environment` (`cmake_version` and `generator` from the key's `tree.json`), `host` (from the manifest's `host`, `null` without it; `logical_cpus` is the machine's core count). The time is the span of the session's commands. |
| `targets` | `nodes` (`id`, `name`, `type`, `imported`, `labels`, `defined_at`, `artifacts`, `sources`) and `edges` (`kind`, `target`, `dependency`, `fragment`, `backtrace`). Edge kinds: `links`, `orders`, `compiles_with`, `depends`. An edge whose `dependency` is `null` carries a `fragment` instead: a link item that is no target, such as `-lm`. |
| `commands` | One per snippet: `id` (`<session>:<n>`, numbered in the order the commands started), `session`, `role`, `command_line`, `argv`, `working_dir`, `result`, `start_ms`, `duration_ms`, `outputs`, `target`, `source`, `language`, `config`, `test_name`, `metrics`, `host_load`, `extra`. `extra` holds the snippet fields that have no field of their own: `stdout`, `stderr`, `targetLabels`, `cmakeContent`, `traceFile` and whatever a newer CMake adds. `target` is the target name as the snippet gives it, `null` for a custom command that belongs to no target; commands are tied to targets by that name, and custom commands through their `outputs`. `command_line` is the line as CMake wrote it. CMake does not shell-quote it, so `argv`, a split of it, is a guess meant for display; read `command_line` for facts. |
| `tests` | The test listing: `name`, `config`, `argv`, `program`, `working_dir`, `defined_at`, `properties`. |
| `attachments` | Files plugins point at: `id` (`<plugin>/<n>`), `kind`, `plugin`, `path` (relative to the store root), `command`. |
| `ext` | Plugin output, one key per plugin id. A plugin writes only its own key. |
| `plugins` | What each assemble plugin did: `id`, `version`, `status`, `elapsed_ms`, `message`, `warnings`. |
| `warnings` | What assemble noticed, for the report to show. |

Times are integer milliseconds since the Unix epoch. Objects are closed: the
schema rejects unknown keys everywhere except `ext`, `extra`, `properties` and
`host.extra`.

## Paths

The run never stores a rooted path field as written on the capture machine. Such
a field is `{"root": ..., "path": ...}`:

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

## Selection

`assemble` takes one build, the newest in the store unless `--build` names one
(a prefix of its name, `latest`, `latest~N` or `label:<name>`). With it come
the `configure/` of its key, and the newest test run and install of the key
that started after the build started and before the next build of the key
started. A `ctest -N` run lists tests and runs none, so it is passed over.
These things only warn, and the warning goes to `warnings`:

- the build's configure was not recorded, which leaves `targets` empty;
- a configure reply that cannot be read, which leaves `source_dir` `null`.

A store with no build gives an empty run: no sessions, a `null` `build_dir`
and a warning, with exit code 0, so `assemble`, `analyze` and `export` can run
in a row in CI.

## Attachments

An attachment points at a file in the store; nothing is copied, so a run whose
operations were pruned keeps attachments whose files are gone. `kind` says
where the file came from. `core.cmake` attaches:

- `cmake-compile-trace`: the `traceFile` of a compile snippet, with that
  command's id in `command`. A trace exists when the project passes
  `-ftime-trace` to a compiler that writes one and the query asks for
  `compileTrace`.
- `cmake-content`: the content file of the configure (targets, labels and the
  project's own `CUSTOM_CONTENT`), without a command.

## Targets and tests

`targets` comes from the File API reply the configure kept. A target's
`labels` come from the content file the configure snippet names, since the
reply does not carry them. Without a configure, or without a reply in it,
`targets` is empty and `warnings` says so. `tests` comes from the `ctest.json`
of the build, or of the configure when the build has none.

Interface and imported targets are nodes like the others, so no edge points at
a missing node. An `INTERFACE` library has type `INTERFACE_LIBRARY`, an
imported target has `imported: true` and keeps its own type. The edges leaving
such a node are its interface, what a consumer inherits: `links` from
`interfaceLinkLibraries` and `compiles_with` from `interfaceCompileDependencies`.
`links`, `orders` and `compiles_with` carry the call that made them. `depends`
is CMake's own `dependencies` list: what the generator makes a target wait
for, with interface libraries looked through, so `app` linking `iface` that
links `deep` has `depends` on `deep`. Use `depends` for build order and the
other kinds to explain why.

## Plugins

The assemble stage runs the plugins `--plugins` selects (default `core.*`) in
dependency order. `core.cmake` hands over the records: sessions, targets,
commands and tests. Other plugins have equal rights, whatever their origin,
through a narrow context: each writes only its own `ext` key and its own
attachments, and a file may be attached only from the folder of an operation of
the pass or its key's `content/`, never a manifest. A plugin that needs command ids requires
`core.cmake` and reads the records. `plugins` lists how each ended. When one
fails, or is skipped, the run is still written without what that plugin put
in it, and the exit code is 1.
