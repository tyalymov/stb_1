# longpole

Find the long pole in your CMake build.

CMake 4.3 and later can record every step of a build: each configure,
compile, link, custom command and test, with its command line, duration,
exit status and the size of what it wrote. longpole switches that recording
on, from the command line or from your `CMakeLists.txt`. It stores what CMake
delivers and tells you what gated the build: the chain of dependent targets
it could not finish before, how many cores were busy from moment to moment,
the slowest translation units and targets, and how big the results are. Your
build does not change. There is no wrapper around it.

It works through CMake's instrumentation API. CMake calls `longpole capture`
after each configure, build, install and test run, and the callback copies
what CMake recorded into the store before CMake deletes it. `longpole
analyze` turns what is stored into a report, and `longpole export` draws the
report for a terminal, a CI job summary or Perfetto. Plugins can add to
the graph that `analyze` builds.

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
builds; `longpole enable` warns when the tree's CMake is older (the one on
PATH, for a tree not configured yet).

Plugins from other packages go into the same environment. For example:
`uv tool install git+https://github.com/tyalymov/longpole --with acme-longpole`.

## Record a build

There are two ways to record. Use one for each build tree. `longpole enable`
refuses a tree that the module records. The module stays off on a tree that
`longpole enable` records, and says so in a status line.

### With `longpole enable`

Nothing in the project changes. Run it once, before you configure the tree:

```sh
longpole enable build        # build is the build directory; it may not exist yet

cmake -S . -B build -G Ninja
cmake --build build
```

```
enabled: build/.cmake/instrumentation/v1/query/longpole.json
```

`longpole disable build` undoes it.

- The callback stores what CMake records in the store given with
  `--store`. It defaults to `.longpole` in the current directory, so run the
  later commands from the same place and add `.longpole/` to your
  `.gitignore`.
- A tree that was configured before `enable` records nothing until you run
  `cmake` on it again. The callback says so after each build.
- A plain `ninja` or `make` in the build tree is recorded, but it reaches the
  store only when the next `cmake` or `ctest` command fires a hook. Until
  then `analyze` does not see it.
- The query is written for the CMake that configured the tree. If you
  configure the tree later with another CMake, run `longpole enable` again.
- The callback is a bare `longpole capture`, found on the `PATH` of whatever
  runs `cmake`. An IDE or a runner with its own environment may not have it.
  CMake then prints only `no such file or directory` and records nothing.

A CI job states once where the store is and which labels to add:

```sh
longpole enable build --store "$RUNNER_TEMP/longpole" \
  --label "sha:$GITHUB_SHA" --label "ci:$GITHUB_RUN_ID"
```

The store, made absolute, and the labels are written into the callback, so
it never has to work out where to write.

### With the CMake module

The project carries a copy of a CMake module, and every configure of the
tree is recorded with no `enable` step. Write the module once and keep it in
the repository:

```sh
mkdir -p cmake
longpole cmake-module > cmake/longpole.cmake
```

Then add two lines to the top-level `CMakeLists.txt`, after `project()`:

```cmake
list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(longpole OPTIONAL)
```

CMake prints where the store is:

```
-- longpole: recording into /tmp/lpd/build/.longpole
```

**The store is inside the build tree, not in the current directory.** Pass
it to every later command, or they look in `./.longpole` and find nothing:

```sh
longpole analyze --store build/.longpole
```

Without `--store`, `analyze` in the source directory finds no build and
writes a report that says so:

```
WARNING: no build recorded in .longpole
longpole: wrote .longpole/reports/no-build/report.json: 6 sections, 0 plugins not ok
```

That report lands in `./.longpole` in the source directory. Delete that
stray directory.

These cache variables change what the module does:

| Variable | Meaning | Default |
|----------|---------|---------|
| `LONGPOLE` | Record this tree. | `ON` |
| `LONGPOLE_STORE` | The store. A relative path is taken from the build directory. | `.longpole` there |
| `LONGPOLE_LABELS` | Labels for everything recorded, a list: `"sha:abc;ci:42"`. | none |
| `LONGPOLE_EXECUTABLE` | The longpole program. | found on `PATH` |

A project sets its defaults with `set(... CACHE ...)` before the `include`.
A build overrides them with `-D`. A CI job can use
`-DLONGPOLE_STORE=... -DLONGPOLE_LABELS="sha:...;ci:..."`.
`-DLONGPOLE=OFF` switches recording off and prints
`-- longpole: off (LONGPOLE is OFF)`. Only the top-level project records.

The module never breaks the build. When it cannot record, it gives one
warning and registers nothing:

```
CMake Warning at cmake/longpole.cmake:66 (message):
  longpole: disabled: longpole not found; install it or set
  LONGPOLE_EXECUTABLE
```

The other reasons are CMake older than 4.3, the Visual Studio or Xcode
generators, and a module that speaks another protocol than the installed
longpole. Write the module again after you upgrade longpole. Because the
module uses the path of the program it found, the `PATH` caveat of `enable`
does not apply.

## From the store to a report

Each configure and build prints one line on standard error when it finishes:

```
longpole: postCMakeBuild: recorded 2026-12-17_11-11-47.0685_5c1d2e/build/2026-12-17_11-11-49.204 (10 snippets)
```

The store keeps one folder per configure of the tree, named by the configure's
time, and under it the configure, each build, each test run and each install,
named by the time they started.

The pipeline is `enable → capture → analyze → export`. You run `enable`
once, CMake runs `capture` at every hook, and you run the other two:

```sh
longpole analyze    # the newest build -> <key>/reports/<build>/report.json, and prints it
longpole export     # report.json     -> terminal, Markdown or Perfetto
```

With the CMake module, add `--store build/.longpole` to each of them.

`analyze` prints the report, and one status line on standard error:

```
longpole: wrote .longpole/2026-12-17_11-11-47.0685_5c1d2e/reports/2026-12-17_11-11-49.204/report.json: 6 sections, 0 plugins not ok
```

`analyze` takes the newest build in the store, the configure that generated
its build system, which supplies the target graph, and the test run and
install that followed the build. It reads them, builds the graph and writes
the report in one go; nothing is written in between. `export` takes the
report of the newest build. Here is the `chain` test project of this
repository, three targets that link one after another, each with a custom
command that generates its source (shortened). On macOS the tool prints
`/tmp` as its real path under `/private`; the output below shows `/tmp/lpd`:

```
build 2026-12-17_11-11-49.204
key: 2026-12-17_11-11-47.0685_5c1d2e
build dir: /tmp/lpd/build
source dir: /tmp/lpd/src

sessions
session   ┃   span ┃   busy ┃ commands ┃ failed
━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━╇━━━━━━━
configure │ 222 ms │ 218 ms │        2 │      0
build     │  1.5 s │  1.4 s │       10 │      0

...

slowest targets
name ┃   time ┃ commands ┃ detail
━━━━━╇━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━
a    │ 686 ms │        3 │ 1 custom, 1 compile, 1 link
b    │ 388 ms │        3 │ 1 custom, 1 compile, 1 link
c    │ 285 ms │        3 │ 1 custom, 1 compile, 1 link

...

critical path, build: 1.4 s lower bound, 88% of the 1.5 s span (under /tmp/lpd/build)
target ┃ kind    ┃   time ┃ what       ┃ waited because
━━━━━━━╇━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
a      │ custom  │ 626 ms │ gen_a.c    │
a      │ compile │  30 ms │ gen_a.c    │ compile gen_a.c reads gen_a.c, written by custom command
       │         │        │            │ gen_a.c
a      │ link    │  30 ms │ liba.dylib │ link liba.dylib reads CMakeFiles/a.dir/gen_a.c.o, written
       │         │        │            │ by compile gen_a.c
b      │ custom  │ 326 ms │ gen_b.c    │ b links a (CMakeLists.txt:40 target_link_libraries); custom
       │         │        │            │ command gen_b.c is a command of b
...

parallelism, build: peak 1 of 16 cores, average 1.0
active 1.4 s, idle 166 ms, single-command tail 1.4 s (100%)
```

The critical path is the part worth reading first. It is the longest chain
of commands that have to wait for each other, and each link says why it
waited: a file one command wrote and the next read, or a dependency between
targets with the line of `CMakeLists.txt` that declared it. However many
cores the machine has, the build cannot finish before that chain does. When
the bound is well below the span, the build was waiting for cores or for an
ordering that CMake does not record.

When a plugin fails, the report is still written without what the plugin
added, and the command exits with 1
([docs/plugins.md](docs/plugins.md#when-a-plugin-fails)).

A store with no build still gets a report, which says so and exits with 0,
so `analyze` then `export` works in a CI job that recorded nothing.

## Plugins

The core of longpole always runs. It builds the execution graph of a build,
adds the waits and writes the six sections of the report. Plugins add to the
graph in between. What ships with longpole:

| Part | What it does | How it runs |
|------|--------------|-------------|
| core graph steps | build the execution graph from the run | always, in `analyze` |
| core analysis steps | add the waits and write `core.summary`, `core.critical_path`, `core.utilization`, `core.sizes`, `core.tests`, `core.timeline` | always, in `analyze` |
| built-in exporters: `core.terminal`, `core.markdown`, `core.perfetto` | draw the report | always, in `export` and in `analyze` for its own output |
| `clang` | adds the headers each compile read, from Clang's `-ftime-trace` | when selected: `--plugins clang` |

`analyze` and `export` take `--plugins`, a comma-separated list of glob
masks. The default is empty: no plugin runs, only the core. The masks are
read left to right: a mask adds the plugins it matches, and `-mask` removes
the ones it matches from what was added so far. Write `--plugins=MASKS` when
the list starts with `-`. `analyze` runs the `enrich` hook of each selected
plugin, `export` its `export` hook.

```sh
longpole analyze --plugins clang                 # the core and clang
longpole analyze --plugins "acme.*,-acme.slow"   # every acme plugin but one
```

longpole refuses an empty mask (`a,,b`, a trailing comma or a lone `-`) and
a mask with a `"` or a space inside it. Masks choose only among plugins
outside the core, so a mask that names the core is refused too:

```
$ longpole analyze --plugins "core.*,clang"
ERROR: --plugins 'core.*,clang': mask 'core.*' matches only built-in ids (core, core.*), which are always on; --plugins chooses only plugins outside the core
```

The `clang` plugin is installed with longpole but not built in. It reads
the `-ftime-trace` files of Clang and adds the headers each compile read to
the graph, so a compile waits for the command that wrote a header it read.
It needs CMake 4.4 or newer and `-DCMAKE_CXX_FLAGS=-ftime-trace`. See
[docs/plugins/clang.md](docs/plugins/clang.md).

A package can add plugins. It registers them in the entry point group
`longpole.plugins`, and longpole imports a plugin only when a mask selects
it. [docs/plugins.md](docs/plugins.md) says how to write one.

## Other commands

```sh
longpole store                         # every configure key with its operations
longpole store show latest             # one operation: hook, host, labels, warnings
longpole store prune --keep 5          # drop all but the 5 newest configure keys
longpole store prune --build latest~1  # drop one build, its report, tests and installs
longpole analyze --build latest~1      # the report of the build before the last
longpole export --perfetto trace.json  # open the timeline in https://ui.perfetto.dev
longpole export --markdown report.md   # a snapshot for a CI job summary
longpole analyze --output-format json  # the report as JSON
longpole disable build                 # stop recording a tree set up with enable
longpole cmake-module --protocol       # the module protocol this longpole speaks
```

An operation is named by `latest`, `latest~N`, `label:<name>`, its id as
`store show` prints it (`<key>/build/<start>`), or a prefix of its UTC start
such as `2026-12-20_19-46`; a configure by its id (`<key>/configure`) or a
prefix of its key.
`analyze --build` and the argument of `export` take a build the same way.
`store prune --key` takes `latest`, `latest~N` or a prefix of a key.

## What the store holds

The files CMake wrote, unchanged, sorted by configure: the snippets of each
configure, build, test run and install, the compile traces CMake 4.4 and later
copy, the configure's content file and, after a configure, the File API reply
the target graph comes from. Next to them are the list of the tree's tests
(from `ctest`) and, per operation, a manifest with what is only knowable at
capture time: the hook, the machine, your labels and warnings about files that
could not be copied. The callback copies and stops. Parsing happens later, in
`analyze`. The layout is described in
[docs/store-format.md](docs/store-format.md). Besides the copies, `capture`
writes the manifests, the test listings and a `tree.json` per configure key,
and `analyze` writes the report of each build it reads, under its configure
key: [docs/report-format.md](docs/report-format.md). What `analyze` reads out of
a build, and the graph the core and the plugins build, stay in memory;
[docs/graph.md](docs/graph.md) describes them.

## Limits

- CMake 4.3 or newer. Older releases do not record anything. CMake 4.4 adds
  captured output and compile traces, and 4.5 adds per-step CPU time and
  peak memory. longpole reads whatever the installed version writes.
- Makefile, Ninja and FASTBuild generators. The instrumentation hooks into
  the command launcher those generators have. Visual Studio and Xcode have
  none, so CMake records nothing there, and the CMake module warns and stays
  off.
- With a multi-config generator, longpole reads the first configuration and
  warns about it.
- A tree configured before you ran `enable` records nothing until you run
  `cmake` on it again.
- The critical path is a lower bound. Waits are modeled on Ninja. These are
  not modeled: the `DEPENDS` of a custom command, objects that come from an
  `OBJECT` library, and the `DEPENDS` and `FIXTURES` of a test. Makefiles
  wait for more than the model shows.
- The core does not look inside the compiler. The `clang` plugin reads
  `-ftime-trace`.
- The recorded steps are what CMake launched. Work that happens outside
  them, such as `ccache` serving a hit, appears only as a short step.

Known behavior of the instrumentation API across CMake releases, as
measured by this project's tests, is in
[docs/cmake-behaviors.md](docs/cmake-behaviors.md).

## Development

```sh
make image   # build the dev image with every CMake and compiler the tests use
make up      # start a container of this checkout; the targets below start it too
make check   # ruff, types, docstrings and every test, in the container
make ci      # what CI runs; it changes no file and runs more tests
make shell   # a shell in the container
```

The tests drive real CMake builds of small test projects and pin what
each CMake release does. They run in the dev image, `.devcontainer/`, which
holds CMake 4.3 to 4.5, GCC and Clang. The host needs only Docker and make.
CI runs `make ci` in the same image on x86_64 and arm64.
[CONTRIBUTING.md](CONTRIBUTING.md) has the make targets and the rules for
code, docstrings, plugins and tests, and [docs/plugins.md](docs/plugins.md)
explains how to write a plugin. [docs/demo.md](docs/demo.md) explains how the demo
recording is made.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
