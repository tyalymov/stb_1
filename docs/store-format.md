# Store format, version 1

The store is where `longpole capture` puts what CMake records, and where
`longpole analyze` reads it. It is a directory: `--store`, which defaults to
`.longpole` in the current directory (the CMake module puts it in the build
directory). Every configure of a build tree gets a folder of its own, the
configure key. The builds, test runs and installs that ran on what that
configure generated lie under it.

```
<store>/
├── <configure key>/                  e.g. 2026-12-20_19-46-44.0911_3fa2c1
│   ├── tree.json                     build_dir, cmake_version, generator
│   ├── content/cmake-<time>.json     the configure's content file
│   ├── configure/                    the configure: manifest.json, its snippets,
│   │                                 fileapi/, ctest.json, trace/
│   ├── build/<op time>/              one build each: manifest.json, snippets,
│   │                                 compile-trace/, ctest.json, trace/
│   ├── test/<op time>/               one ctest run each
│   ├── install/<op time>/            one `cmake --install` each
│   ├── other/<op time>/              snippets of a role this longpole does not know
│   └── reports/<build op time>/      what `analyze` writes for one build of the key
└── reports/no-build/                 the report of a store with no build
```

Nothing is normalised at capture time. The callback runs while CMake is
about to delete its data, so it sorts the snippets into operations, copies
them unchanged and stops. `longpole analyze` parses them when it reads a
build; [graph.md](graph.md) describes the run it reads and the graph the
core builds from it.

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
their names as strings.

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
| anything else | one `other/<op time>/` per key and index, with a warning |

The key of an operation comes from the `cmakeContent` of its snippets. Every
snippet but a `test` names the content file of the configure that generated
the build system. So a build whose configure was not recorded still lands under
the right key.

These are left out, with a warning on standard error:

- a snippet that no build, test run or install holds, such as the steps that
  finished before an interrupted `cmake --build` on CMake 4.3 and 4.4, or the
  steps of a plain `ninja` run when the next hook fires within about 50 ms
  of ninja returning, before its `build` snippet is written
  (`docs/cmake-behaviors.md`, row 22);
- every snippet of a tree that was configured before recording started: it
  names no content file, so there is no key. Configure the tree once more;
- a configure whose generate step failed. CMake fires no hook for it, and its
  `configure` and `generate` snippets name the content file of the configure
  before it, or none when it was the tree's first configure. They arrive with
  the next hook, and storing them would put a failed configure under the key
  of a good one;
- a snippet that is not UTF-8, not a JSON object, or lacks `role`, `timeStart`
  or `duration`. The other snippets of the index are stored.

The store is written one operation at a time, each whole or not at all: the
callback fills a staging folder inside the key and renames it into place.
A folder without `manifest.json` is not complete, and readers skip it, as they
skip names that start with a dot. Every snippet the index lists is read before
anything is written, so when one is already gone, nothing of the index is
stored and the callback exits 1. An error after that, such as a snippet that
vanishes while it is copied or a full disk, also exits 1, and the operations
stored before it stay.

## tree.json

Written by the first operation of a key, from the tree's `CMakeCache.txt`.

| Field | Type | Meaning |
|-------|------|---------|
| `build_dir` | string | Build tree from the index, with symlinks resolved (`/private/var/...` rather than `/var/...` on macOS). |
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
| `tool_version` | string | longpole version that stored the operation. |
| `hook` | string | Hook whose index delivered the operation (`postGenerate`, `postCMakeBuild`, `postCTest`, `postCMakeInstall`, ...). A plain `ninja` build arrives with the next hook. |
| `labels` | array of strings | What `enable --label` or `LONGPOLE_LABELS` gave the callback. |
| `host` | object or null | The index's `staticSystemInformation` as CMake wrote it: OS, host name, processor, `numberOfLogicalCPU`, memory. |
| `warnings` | array of strings | What could not be stored while the rest is usable: a referenced file that is missing, or the test listing. In `other/`, also the roles this longpole does not know. In a build of a plain `ninja` or `make` run without a `compile`, `link` or `custom` snippet, a note that either nothing was out of date or the steps reached an earlier hook before the run's `build` snippet and were dropped there (`docs/cmake-behaviors.md`, row 22). `analyze` copies the warnings of the operations it reads into the report. |

## The files of an operation

The snippets lie at the top of the operation's folder, byte for byte, under
the names CMake gave them. The files they point at keep their path relative to
CMake's data directory:

- `compile-trace/`: a compile snippet's `traceFile`, present when the project
  passes `-ftime-trace` and the query asks for `compileTrace`. A reader resolves
  `traceFile` against the operation's folder.
- `trace/`: the index's own `trace`, a Google Trace Event file. It goes with the
  newest operation of the kind of the hook (`postGenerate` the configure,
  `postCMakeBuild` a build, `postCTest` a test run, `postCMakeInstall` an
  install). An index of `postCMakeWorkflow` holds no snippets, and its trace is
  not stored.

A referenced file that is missing, absolute or climbs out with `..` is not
copied and leaves a warning in the manifest. The index itself is not stored:
the manifest keeps its hook and its `staticSystemInformation`.

Neither the callback nor the readers validate against the vendored schema. A
CMake newer than the schema writes fields and versions it forbids. Such data is
still stored and still reads, and unknown snippet fields land in a command's
`extra` in the run ([graph.md](graph.md)). The schema serves the tests, which check
longpole's reading of the format against CMake's own description of it.

### configure/fileapi/

A copy of `<build>/.cmake/api/v1/reply/`, taken with the newest configure of an
index, right after CMake rewrote it. It answers the query that `enable` planted,
or the module's `cmake_file_api(QUERY ...)`: codemodel version 2 (targets,
dependencies, sources, artifacts) and toolchains version 1. The module's answer
is a shared query: `codemodel-v2` is listed at the top of the reply index, not
under `client-longpole`. `analyze` reads both forms
(`docs/cmake-behaviors.md`, row 17). Builds carry no reply of their own: the
graph a build ran on is the one of its key's configure. The toolchains object
is kept for a person to read; no stage reads it.

### ctest.json

The tests of the tree as `ctest --show-only=json-v1` lists them. The configure
of a `postGenerate` index and the newest build of a `postCMakeBuild` index each
get one. The listing is taken from a copy of the tree's `CTestTestfile.cmake`
files, because `ctest` run inside the callback waits forever on CMake's
instrumentation lock. Working directories in it name the build tree, not the
copy. A test whose program was not built yet has no `command` in the configure's
listing, so the build's is the complete one. When `ctest` cannot be found or
fails, the file is absent and the manifest's `warnings` say why.

A plain `ninja` or `make` build arrives with the hook of the next command, so
it has no listing of its own. A reader takes the newest listing of the key
taken at or before the build: the build's own, else that of the newest earlier
build, else the configure's.

## Order

Readers list operations by start: `longpole store`, and `latest` and `latest~N`
in a reference. The configure is the exception: it comes first in its key. Its
time is the end of its generate step, and a `cmake --build` that re-runs CMake
starts before that, so by start alone the build would come before the
configure it ran on. For this order, the configure takes the start of the first
operation of its key.

## Reading a pass

`longpole analyze` reads one pass: a build and the `configure/` of its key.
With them come the newest test run and install of the key that started after
the build started and before the next build of the key started. The window
opens at the build's start, not its end: a plain `ninja` build's snippet ends
after the next command has started. A `ctest -N` run lists tests and runs
none; it is passed over.

`longpole store prune --build` deletes the build's report and the test runs
and installs of the build's window with it. They belong to its pass, and without the build they
would fall into the window of the build before it.
