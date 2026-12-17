# longpole

Find the long pole in your CMake build.

CMake 4.3 and later can record every step of a build: each configure,
compile, link, custom command and test, with its command line, duration,
exit status and the size of what it wrote. longpole switches that recording
on, stores what it delivers, and tells you what actually gated it: the
chain of dependent targets the build could not finish before, how many
cores were busy from moment to moment, the slowest translation units and
targets, and how big the results are. Your project does not change. There
is no wrapper around the build.

It works through CMake's instrumentation API. One query file tells CMake to
call `longpole capture` after each configure, build, install and test run;
the callback copies what CMake recorded into a capture before CMake deletes
it. Later commands turn captures into a run, add the graph of what waited for
what, and write a report that the exports draw from.

## Install

longpole is not on PyPI yet. Until the first release, install from the
repository:

```sh
uv tool install git+https://github.com/tyalymov/longpole
# or
pipx install git+https://github.com/tyalymov/longpole
# or, inside a virtual environment
pip install git+https://github.com/tyalymov/longpole
```

You need Python 3.11 or newer and CMake 4.3 or newer on the machine that
builds; `longpole enable` warns when the CMake on PATH is older.

## Use

Turn recording on once, then build as you always do. Runs go to the store
given with `--store`; locally it defaults to `.longpole` in the current
directory, so run the commands from the same place (and add `.longpole/` to
your `.gitignore`):

```sh
longpole enable build        # before you configure the tree

cmake -S . -B build -G Ninja
cmake --build build
```

Each configure and build prints one line on standard error when it finishes:

```
longpole: postCMakeBuild recorded as 20261217T064431.866Z-db5e56: 10 snippets (longpole assemble)
```

Captures are raw. Four commands turn them into something to read, each one
reading the file the one before wrote:

```sh
longpole assemble   # captures of one tree -> runs/<id>/run.json
longpole enrich     # run.json             -> enriched.json: actions, files, waits
longpole analyze    # enriched.json        -> report.json, and prints it
longpole export     # report.json          -> terminal, Markdown or Perfetto
```

Each command takes the newest run by default. `assemble` picks the newest
configure capture of the tree and the build captures after it; that configure
supplies the target graph. Here is the `chain` fixture of this repository,
three targets that link one after another, each with a custom command that
generates its source (shortened):

```
run 20261217T072655.533Z-02e85f
build dir: /tmp/lpd/build
source dir: /tmp/lpd/src

sessions
session   ┃   span ┃   busy ┃ commands ┃ failed
━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━╇━━━━━━━
configure │ 241 ms │ 236 ms │        2 │      0
build     │  1.7 s │  1.3 s │       10 │      0

slowest targets
name ┃   time ┃ commands ┃ detail
━━━━━╇━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━
a    │ 678 ms │        3 │ 1 custom, 1 compile, 1 link
b    │ 376 ms │        3 │ 1 custom, 1 compile, 1 link
c    │ 278 ms │        3 │ 1 custom, 1 compile, 1 link

critical path, build: 1.3 s lower bound, 79% of the 1.7 s span
target ┃ kind    ┃   time ┃ what       ┃ waited because
━━━━━━━╇━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
a      │ custom  │ 626 ms │ gen_a.c    │
a      │ compile │  23 ms │ gen_a.c    │ compile gen_a.c reads gen_a.c, written by custom command
       │         │        │            │ gen_a.c
a      │ link    │  29 ms │ liba.dylib │ link liba.dylib reads CMakeFiles/a.dir/gen_a.c.o, written
       │         │        │            │ by compile gen_a.c
b      │ custom  │ 324 ms │ gen_b.c    │ b links a (CMakeLists.txt:40 target_link_libraries);
       │         │        │            │ custom command gen_b.c is a command of b
...

parallelism, build: peak 1 of 16 cores, average 1.0
active 1.3 s, idle 289 ms, single-command tail 1.3 s (100%)
```

The critical path is the part worth reading first. It is the longest chain
of commands that have to wait for each other, and each link says why it
waited: a file one command wrote and the next read, or a dependency between
targets with the line of `CMakeLists.txt` that declared it. However many
cores the machine has, the build cannot finish before that chain does. When
the bound is well below the span, the build was waiting for cores or for an
ordering that CMake does not record.

Other commands:

```sh
longpole captures                      # every capture, oldest first
longpole captures show latest~1        # the manifest of the capture before the last
longpole captures prune --keep 20      # drop old captures
longpole runs                          # every run, with the stages it has reached
longpole runs show latest              # one run
longpole runs prune --keep 5           # drop old runs, keep their captures
longpole export --perfetto trace.json  # open the timeline in https://ui.perfetto.dev
longpole export --markdown run.md      # a snapshot for a CI job summary
longpole analyze --output-format json  # the report as JSON
```

A run reference is an id or a prefix of one, `latest`, `latest~N`,
`label:<name>`, or the path of a run directory. Captures take the same forms.

## What a capture holds

The files CMake wrote, unchanged: the index, one snippet per launched step
and, after a configure, the File API reply the target graph comes from.
Next to them a manifest with what is only knowable at capture time: the
hook, the tree, the CMake version and generator, ccache's
counters and your labels. The callback copies and stops; parsing happens
later, in `assemble`. The layout is described in
[docs/dump-format.md](docs/dump-format.md). The files the later stages write
are in [docs/run-format.md](docs/run-format.md),
[docs/enriched-format.md](docs/enriched-format.md) and
[docs/report-format.md](docs/report-format.md).

Captures live in the store `enable` was given, `./.longpole` by default. The
store, made absolute, and any
`enable --label NAME` are written into the callback itself, so the callback
never has to work out where to write and a CI job can say once where its
captures go and how they are tagged. `enable --plugins MASKS` picks the
plugins the callback runs, as comma-separated glob masks where
`-mask` excludes (default `core.*`; write `--plugins=MASKS` when the list
starts with `-`):

```sh
longpole enable build --store "$RUNNER_TEMP/longpole" \
  --label "sha:$GITHUB_SHA" --label "ci:$GITHUB_RUN_ID"
```

## Limits

- CMake 4.3 or newer; older releases do not record anything. CMake 4.4
  adds captured output, 4.5 adds per-step CPU time and peak memory, and
  longpole reads whatever the installed version writes.
- Makefile, Ninja and FASTBuild generators. The instrumentation hooks into
  the command launcher those generators have; Visual Studio and Xcode have
  none, so CMake records nothing there.
- A tree configured before you ran `enable` records only the outer build
  step, and no target graph, until you run `cmake` on it again; the report
  tells you when that is the case.
- Within a target, compile steps and independent custom commands are taken
  to run in parallel and link steps one after another. That is exact for
  the usual shapes and never worse than the sum of the target's steps.
- Where the time inside a compiler goes (which header, which template) is
  not something CMake records, and longpole does not read compiler-specific
  traces.
- The recorded steps are what CMake launched. Work that happens outside
  them, such as `ccache` serving a hit, appears only as a short step.
- The callback is `longpole capture`, found on the PATH of whatever runs
  `cmake`. An IDE or a runner with its own environment may not have it; CMake
  then prints only `no such file or directory` and records nothing.

Known behaviour of the instrumentation API across CMake releases, as
measured by this project's tests, is in
[docs/cmake-behaviors.md](docs/cmake-behaviors.md).

## Development

```sh
uv sync                 # environment with the pinned dependencies
make check              # lint, types, docstrings, tests
```

The tests drive real CMake builds of small fixture projects and pin what
each CMake release does, so they need CMake 4.3 or newer and a C and C++
toolchain; the dev container in `.devcontainer/` has both. `LONGPOLE_CMAKE`
selects a `cmake` that is not first on `PATH`, and CI runs the tests on
every release line. [CONTRIBUTING.md](CONTRIBUTING.md) has the rules for
code and docstrings. [docs/demo.md](docs/demo.md) explains how the demo
recording is made.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
