# Store format, version 1

The store is where `longpole capture` puts what CMake records, and where
`longpole report` reads it. It is a directory, and every command that reads
or writes a store takes it as its first argument. The CMake module puts it in
the build directory. Every configure of a build tree gets a folder of its
own, the configure key. The builds, test runs and installs that ran on what
that configure generated lie under it.

The store holds only what `capture` wrote. A report is a file derived from
the store: `longpole report` writes it where `--output` says, and it never
lies in the store. Only `longpole store prune` deletes from the store
([Pruning](#pruning)).

```
<store>/
├── <configure key>/                  e.g. 2026-12-20_19-46-44.0911_3fa2c1
│   ├── tree.json                     build_dir, source_dir, cmake_version, generator
│   ├── content/cmake-<time>.json     the configure's content file
│   ├── configure/                    the configure: manifest.json, its snippets,
│   │                                 fileapi/, ctest.json
│   ├── build/<op time>/              one build each: manifest.json, snippets,
│   │                                 compile-trace/, ctest.json
│   ├── test/<op time>/               one ctest run each
│   └── install/<op time>/            one `cmake --install` each
```

Nothing is normalised at capture time. The callback runs while CMake is
about to delete its data, so it sorts the snippets into operations, copies
them unchanged and stops. `longpole report` parses them when it reads a
build. [graph.md](graph.md#which-operations) says which operations it reads
with a build, and the rest of that page describes the graph the core
builds.

## Names

All times in names are UTC, so a name does not depend on the time zone of the
machine that built.

- **Configure key**: the time in the name of the configure's content file, then
  `_` and the first six hex digits of the sha256 of the build directory with
  symlinks resolved. CMake names its content file
  `content/cmake-2026-12-20T19-46-44-0911.json`; the key is
  `2026-12-20_19-46-44.0911_3fa2c1`. The hash keeps two trees that share a store
  apart.
- **Operation time**: the `timeStart` of the operation's head snippet, as
  `YYYY-MM-DD_HH-MM-SS.mmm`. When a folder of that name exists, the next one gets
  `-2`, `-3` and so on.

The four digits after the dot in a key are milliseconds padded to four, not a
fraction. So `.0911` in a key and `.911` in an operation time are the same
moment. Readers order keys and operations by the times they hold, never by
their names as strings. Operations of one key and one time are ordered by kind
(configure, build, test, install), then by the number of the suffix, and the
name without a suffix comes first.

## How an index is split

CMake calls the callback once per hook with an index of every snippet written
since the last hook. One index may hold several operations. A build run
straight through `ninja` or `make` has no hook of its own, so its snippets
arrive with the next hook of any kind. Each snippet goes by its `role`:

| Role | Goes to |
|------|---------|
| `configure`, `generate` | `configure/` of the key their `cmakeContent` names |
| `cmakeBuild`, `build` | a new `build/<op time>/`; this is the head of a build |
| `compile`, `link`, `custom` | the build whose `[timeStart, timeStart + duration]` holds their `timeStart` |
| `ctest` | a new `test/<op time>/` |
| `test` | the test run that holds its `timeStart` |
| `cmakeInstall` | a new `install/<op time>/` |
| `install` | the build or install that holds its `timeStart`: `cmake --build --target install` and `ninja install` write it inside the build, `cmake --install` writes none |

The key of an operation comes from the `cmakeContent` of its snippets. Every
snippet but a `test` names the content file of the configure that generated
the build system. So a build whose configure was not recorded still lands under
the right key. A build or install holds only the snippets that name its own
content file.

Under Ninja a build can record its start a few milliseconds after its first
step started (`docs/cmake-behaviors.md`, row 18). So a step that no interval
holds joins the `build` of its content file that started while the step ran,
when there is exactly one. The operation time stays that of the head.

These are left out, with a warning on standard error:

- a snippet that no build, test run or install holds. Examples are the
  steps that finished before an interrupted `cmake --build` on CMake 4.3
  and 4.4. Others are the steps of a plain `ninja` run when the next hook
  fires within about 50 ms of ninja returning, before its `build` snippet
  is written (`docs/cmake-behaviors.md`, row 22);
- every snippet of a tree that was configured before recording started: it
  names no content file, so there is no key. Configure the tree once more;
- a configure whose generate step failed. CMake fires no hook for it, and its
  `configure` and `generate` snippets name the content file of the configure
  before it, or none when it was the tree's first configure. They arrive with
  the next hook, and storing them would put a failed configure under the key
  of a good one;
- a snippet that is not UTF-8, not a JSON object, or lacks `role`, `timeStart`
  or `duration`. The other snippets of the index are stored;
- a snippet of a role that is not in the table above.

The store is written one operation at a time, each whole or not at all: the
callback fills a staging folder inside the key and renames it into place.
A folder without `manifest.json` is not complete, and readers skip it, as they
skip names that start with a dot. A capture that is killed leaves its
`.staging-*` folder behind ([Pruning](#pruning)). Every snippet the index
lists is read before anything is written, so when one is already gone, nothing of the index is
stored and the callback exits 1. An error after that, such as a snippet that
vanishes while it is copied or a full disk, also exits 1, and the operations
stored before it stay.

## tree.json

Written by the first operation of a key, from the tree's `CMakeCache.txt`.

| Field | Type | Meaning |
|-------|------|---------|
| `build_dir` | string | Build tree from the index, with symlinks resolved (`/private/var/...` rather than `/var/...` on macOS). |
| `source_dir` | string or null | `CMAKE_HOME_DIRECTORY` of the cache, with symlinks resolved. |
| `cmake_version` | string or null | Version of the CMake that configured the tree. |
| `generator` | string or null | Generator of the build tree. |

## content/

The content file of the key's configure, copied once. It holds the targets of
the project with their labels and the project's own `CUSTOM_CONTENT`. A
snippet's `cmakeContent` is relative to the key's folder. CMake deletes the
content files of older configures, so when the first operation of a key comes
late the file may be gone; the operation's manifest then says so.

## manifest.json

One per operation, written last.

| Field | Type | Meaning |
|-------|------|---------|
| `format_version` | integer | `1` for this layout. A reader refuses any other number. |
| `hook` | string | Hook whose index delivered the operation (`postGenerate`, `postCMakeBuild`, `postCTest`, `postCMakeInstall`). A plain `ninja` build arrives with the next hook. |
| `labels` | array of strings | The `LONGPOLE_LABELS` of the key's configure, also when a plain `ninja` build arrives after a reconfigure changed them. When that configure is not stored, what the delivering callback got. |
| `host` | object or null | The index's `staticSystemInformation` as CMake wrote it: OS, host name, processor, `numberOfLogicalCPU`, memory. |
| `warnings` | array of strings | What could not be stored while the rest is usable: a referenced file that is missing, or the test listing. A build of a plain `ninja` or `make` run without a `compile`, `link` or `custom` snippet gets a note. Either nothing was out of date, or the steps reached an earlier hook before the run's `build` snippet and were dropped there (`docs/cmake-behaviors.md`, row 22). `report` copies the warnings of the operations it reads into the report. |
| `listing_config` | string or null | The `-C` of the operation's `ctest.json`, null when `ctest` got none or the operation has no listing of its own. |

## The files of an operation

The snippets lie at the top of the operation's folder, byte for byte, under
the names CMake gave them. The files they point at keep their path relative to
CMake's data directory:

- `compile-trace/`: a compile snippet's `traceFile`, present when the project
  passes `-ftime-trace` and the query asks for `compileTrace`. A reader resolves
  `traceFile` against the operation's folder.

A referenced file that is missing, absolute or climbs out with `..` is not
copied and leaves a warning in the manifest. A reader does not follow an
absolute name or one with `..` either. The index itself is not stored:
the manifest keeps its hook and its `staticSystemInformation`.

A snippet field this longpole has no column for lands in the table
`command_extra` of the report ([schema.md](schema.md)).

### configure/fileapi/

A copy of `<build>/.cmake/api/v1/reply/`, taken with the newest configure of an
index, right after CMake rewrote it. It answers the module's
`cmake_file_api(QUERY ...)`: codemodel version 2 (targets, dependencies,
sources, artifacts). The query is a shared one, so
`codemodel-v2` is listed at the top of the reply index, under no client
(`docs/cmake-behaviors.md`, row 17). Builds carry no reply of their own: the
graph a build ran on is the one of its key's configure.

### ctest.json

The tests of the tree as `ctest --show-only=json-v1` lists them. The configure
of a `postGenerate` index and the newest build of a `postCMakeBuild` index each
get one. `ctest` lists the tests of the configuration (`-C`) that the snippets
of that operation name. When they name none or more than one, it takes the
tree's `CMAKE_BUILD_TYPE`. A multi-config tree without either gets no listing.
The listing is taken from a copy of the tree's
`CTestTestfile.cmake` files, because `ctest` run inside the callback waits forever on CMake's
instrumentation lock. Working directories in it name the build tree, not the
copy. A test whose program was not built yet has no `command` in the configure's
listing, so the build's is the complete one. When the test files cannot be
copied, or `ctest` cannot be found or fails, the file is absent and the
manifest's `warnings` say why.

A plain `ninja` or `make` build arrives with the hook of the next command, so
it has no listing of its own. [graph.md](graph.md#targets-and-tests) says
which listing `report` reads then.

## Order

`longpole store` lists operations by start, and `latest` and `latest~N` count
builds in that order. The configure is the exception: it comes first in its
key. Its time is the end of its generate step. A `cmake --build` that re-runs
CMake starts before that, so by start alone the build would come before the
configure it ran on. For this order, the configure takes the start of the
first operation of its key.

## Pruning

The store grows with every build. Nothing deletes from it on its own:
deleting data is something a person or a script asks for, with
`longpole store prune`. It has one rule, the age: everything that started
longer than `--older-than AGE` ago goes. AGE is a Cyclopts duration: a number and
a unit, such as `30m`, `12h` or `90d`, or several of them, such as `1h30m`.
It is not negative and at most `36500d`. The default is `30d`.

The rule applies to each build, test run and install on
its own. A configure stays while its key holds something newer, because the
newer operations ran on it. A key with nothing newer goes as a whole. The
time of the key itself counts as an operation.

Prune prints each deleted item as a path in the store, one per line. It deletes key by key, oldest first.
When a key it would touch holds a `.staging-*` folder, prune leaves the key
alone, because it cannot tell a running capture from a killed one. It names
the folder on standard error, and the exit code is 1. Remove the folder
when no capture runs. A folder that cannot be deleted is named the same
way, and prune goes on with the rest. Do not run prune while a build
records into the store: a capture that starts during the prune, or that
writes `tree.json` or `content/` outside its staging folder, can lose its
data.
