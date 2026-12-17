# Capture format, version 4

A capture is what `longpole capture` writes for one CMake instrumentation
index and what `longpole assemble` reads; `longpole captures` lists and
shows it. It is a directory (or a `.tar.zst`
of that directory) holding a manifest and the files CMake wrote, unchanged,
kept under the name of the part of longpole that stored them, `core.cmake`.
Nothing is normalised at capture time: the callback runs while CMake is about
to delete its data, so it copies and stops. `longpole assemble` parses
`raw/core.cmake/` once into `run.json` (`docs/run-format.md`), and no later
stage reads `raw/`.

```
<capture-id>/
  manifest.json      where, when and how it was captured
  raw/
    core.cmake/
      index.json     the index exactly as CMake passed it to the callback
      data/          every snippet the index listed, unchanged, and the files they point at
      fileapi/       the File API reply directory, copied after a configure
      ctest.json     `ctest --show-only=json-v1` for the tree, after a configure and after a build
```

The directory name is the capture id, and nothing inside the dump repeats it.
Capture ids are time-ordered: `YYYYMMDDTHHMMSS.mmmZ-xxxxxx`, UTC capture time
to the millisecond plus six random hex digits, so the capture time is read
from the name. A store is `captures/<capture-id>/` and nothing else: listing
`captures/` by name lists the captures in order, and the last name is the
newest capture.

## manifest.json

| Field | Type | Meaning |
|-------|------|---------|
| `format_version` | integer | `4` for this layout. A reader refuses any other number. |
| `tool_version` | string | longpole version that wrote the dump. |
| `hook` | string | CMake hook that produced the index (`postGenerate`, `postCMakeBuild`, `postCTest`, ...). |
| `build_dir` | string | Build tree from the index, with symlinks resolved (`/private/var/...` rather than `/var/...` on macOS). |
| `environment` | object | See below. |
| `labels` | array of strings | What `enable --label` or `LONGPOLE_LABELS` gave the callback. |
| `plugins` | array of objects | What each capture plugin did, in the order they ran (a plugin needed by another runs first). See below. |

Each entry of `plugins`:

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string | Plugin id; its files are in `raw/<id>/`. `core.cmake` is built in; other plugins come from installed packages that register under the `longpole.plugins` entry point group. |
| `version` | string | Plugin version that ran. |
| `status` | string | `ok`, `failed` or `skipped`. |
| `elapsed_ms` | integer | Wall time the plugin took. |
| `message` | string or null | Why it failed, or why it was skipped, e.g. `needs core.cmake, which failed`. |
| `warnings` | array of strings | Things it could not do that leave its files usable. |

A plugin that fails does not lose the capture, and neither does one that is
skipped because a plugin it needs failed (it has no `raw/<id>/`): the manifest is still written,
with that plugin marked `failed` or `skipped`, and the callback exits 1. A capture whose
`core.cmake` failed may lack `raw/core.cmake/index.json`; it lists with no steps.
`assemble` skips such a capture with a warning, and refuses it when it is
named with `--capture`.

`environment` holds what is true only at capture time:

| Field | Type | Meaning |
|-------|------|---------|
| `cmake_version` | string or null | Version of the CMake that configured the tree, from its cache. |
| `generator` | string or null | Generator of the build tree. |
| `cpu_count` | integer or null | Logical CPUs seen by longpole at capture time. |
| `ccache` | object or null | `ccache --print-stats` as key/value strings. |

## raw/core.cmake/index.json and raw/core.cmake/data/

The index and its snippets, byte for byte, as described by the CMake
instrumentation API (`Help/manual/cmake-instrumentation.7.rst` in the CMake
sources). Snippet paths inside the copied index still name CMake's data
directory; readers resolve them against `raw/core.cmake/data/` instead.

The files the snippets point at are copied to the same relative path under
`data/`, once each: `content/` (a snippet's `cmakeContent`), `compile-trace/`
(a compile snippet's `traceFile`, present when the project passes
`-ftime-trace` and the query asks for `compileTrace`) and `trace/` (the
index's `trace`). One that is missing, absolute or climbs out with `..`
is not copied and leaves a warning in the manifest.

Neither the callback nor the readers validate against the vendored schema:
a CMake newer than it writes fields and versions the schema forbids, and the
point of keeping raw files is that such a dump is still stored and still
reads, unknown snippet fields landing in a command's `extra` in `run.json`. The schema serves the
tests, which check longpole's reading of the format against CMake's own
description of it.

## raw/core.cmake/ctest.json

The tests of the tree as `ctest --show-only=json-v1` lists them, written by
the `postGenerate` and `postCMakeBuild` captures. The listing is taken from a
copy of the tree's `CTestTestfile.cmake` files, because `ctest` run inside the
callback waits forever on CMake's instrumentation lock; working directories
in it name the build tree, not the copy. A test whose program was not built
yet has no `command` in the `postGenerate` listing, so the one after a build is
the complete one. When `ctest` cannot be found or fails, the file is absent and
the plugin's `warnings` in the manifest say why.

## raw/core.cmake/fileapi/

A copy of `<build>/.cmake/api/v1/reply/`, taken by the `postGenerate` hook
right after CMake rewrote it. It answers the query that `enable` planted, or the module's
`cmake_file_api(QUERY ...)`: codemodel version 2 (targets, dependencies,
sources, artifacts) and toolchains version 1. The module's answer is a shared
query: `codemodel-v2` is listed at the top of the reply index, not under
`client-longpole`. `assemble` reads both forms (`docs/cmake-behaviors.md`, row 17).

Only a configure's capture carries this directory. A build capture has none,
because the launcher that records its steps was written into the build system
by the configure before it, and the graph did not change since. A build with
no configure capture before it, which happens when the tree was generated
before recording was enabled, has no graph until the next `cmake` run on the
tree.

`longpole assemble` reads the target graph from the reply of the configure
capture of the run, and the source directory with it (`paths.source` of the
codemodel). The build captures of the run do not carry a graph of their own.
The toolchains object is kept in the copy for a person to read; no stage reads it.
Runs refer to files in a capture (`docs/run-format.md`), so they
are only as durable as the captures.
