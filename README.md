# longpole

Find the long pole in your CMake build.

CMake 4.3 and later can record every step of a build: each configure,
compile, link, custom command and test. For each step it records the command
line, the duration, the exit status and the size of what it wrote. longpole turns that recording on
with a CMake module and stores what CMake delivers. Then it writes a report
of one build: a SQLite file with the facts CMake recorded and the graph of
what waited for what. You ask the report with SQL: the chain of steps that
gated the build, the slowest translation units and targets, who reads a
header. Your build does not change. There is no wrapper around it.

It works through CMake's instrumentation API. CMake calls `longpole capture`
after each configure, build, install and test run. The callback copies what
CMake recorded into the store before CMake deletes it. `longpole
report` turns what is stored into `report.db`, and `longpole query` or any
SQLite client reads it. Plugins can add to the graph that `report` builds.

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
builds; the CMake module warns when the tree's CMake is older.

Plugins from other packages go into the same environment. For example:
`uv tool install git+https://github.com/tyalymov/longpole --with acme-longpole`.

## Record a build

Recording has one switch: the CMake module `longpole.cmake`. When CMake
includes it, it registers the callback with `cmake_instrumentation()` and
asks for the File API reply with `cmake_file_api()`. Every configure of the
tree is then recorded.

How the module is distributed is not decided yet. For now, take the file
from the longpole repository, where it is `src/longpole/cmake/longpole.cmake`,
or from an installed longpole. To find it there, run this with the Python
that the first line of the `longpole` script names
(`head -1 "$(command -v longpole)"`):

```sh
python -c "import longpole, pathlib; print(pathlib.Path(longpole.__file__).parent / 'cmake' / 'longpole.cmake')"
```

There are two ways to include it.

To record every build of a project, copy the module into the project and
keep it in the repository:

```sh
mkdir -p cmake
cp <the path it printed> cmake/
```

Then add two lines to the top-level `CMakeLists.txt`, after `project()`:

```cmake
list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(longpole OPTIONAL)
```

To record a project without changing it, name the module when you
configure. CMake includes it in the first `project()` call of the top-level
project:

```sh
cmake -S src -B build -G Ninja -DCMAKE_PROJECT_TOP_LEVEL_INCLUDES=/path/to/longpole.cmake
```

Either way, CMake prints where the store is:

```
-- longpole: recording into /tmp/lpd/build/.longpole
```

The store is inside the build tree, not in the current directory. Pass it to
every later command as the first argument.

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
`-- longpole: off (LONGPOLE is OFF)`. Only the top-level project records:
a copy of the module in a dependency does nothing.

The module never breaks the build. When it cannot record, it gives one
warning and registers nothing:

```
CMake Warning at cmake/longpole.cmake:65 (message):
  longpole: disabled: longpole not found; install it or set
  LONGPOLE_EXECUTABLE
```

The other reasons are CMake older than 4.3 and the Visual Studio or Xcode
generators.

The module registers this callback, with one `--label` for each label:

```sh
longpole capture --module-protocol 1 --label=sha:abc STORE INDEX
```

CMake appends `INDEX`, the index file of the hook, and you never run the
command yourself. The module and longpole must speak the same protocol.
Without `--module-protocol`, `capture` takes the protocol of the installed
longpole, so it always compares the two. When they differ, `capture` stores
nothing at the first hook and names the module file to copy again. Copy the
module again after you upgrade longpole.

Each configure and build prints one line on standard error when it is
stored:

```
longpole: postGenerate: recorded 2026-12-26_09-35-19.0631_182231/configure (2 snippets)
longpole: postCMakeBuild: recorded 2026-12-26_09-35-19.0631_182231/build/2026-12-26_09-35-19.740 (10 snippets)
```

A plain `ninja` or `make` in the build tree is recorded, but it reaches the
store only when the next `cmake` or `ctest` command fires a hook. Until then
`report` does not see it.

Every command takes `--log-level` before the command word, such as
`longpole --log-level debug report build/.longpole`. The levels are `debug`,
`info`, `warning` (the default) and `error`.

## Write a report

`longpole report` reads one build from the store and writes its report. It
prints the path of the report, so a script can pass it on:

```sh
$ longpole report build/.longpole
report.db
```

`report` takes the newest build in the store, the configure that generated
its build system, which supplies the target graph, and the test run and
install that followed the build. It writes the facts, the execution graph,
what the selected plugins add and the waits into one SQLite file. The
options:

| Option | Meaning | Default |
|--------|---------|---------|
| `--build` | The build to report: `latest`, `latest~N`, `label:<name>`, its id or a prefix of its UTC start, such as `2026-12-20_19-46`. | `latest` |
| `--plugins` | Plugins to run besides the core, as comma-separated glob masks (see [Plugins](#plugins)). | none |
| `--output` | The report file. An existing file is replaced. | `./report.db` |

The report is written under a temporary name and renamed into place when it
is complete. When the core fails, the file at `--output` stays as it was. A
store with no build still gets a report, which says so and exits with 0, so
`report` works in a CI job that recorded nothing.

The report is not kept in the store. It is a file you can rebuild from the
store at any time, and it lies where `--output` puts it.

## Query the report

`longpole query` runs one SQL statement on a report and prints the rows. It
opens the report read-only and refuses any statement that would write. Here
is the `chain` test project of this repository: three targets that link one
after another, each with a custom command that generates its source.

```console
$ longpole query report.db "SELECT build, generator, cmake_version FROM meta"
build                    generator  cmake_version
2026-12-26_09-35-19.740  Ninja      4.5.1
```

The targets, slowest first, with the number of their actions:

```console
$ longpole query report.db "
SELECT tf.name AS target, count(DISTINCT a.node_id) AS actions, sum(c.duration_ms) AS ms
FROM target_facts tf
JOIN targets t ON t.target_fact_id = tf.id
JOIN edges e ON e.target_id = t.node_id AND e.type = 'belongs_to'
JOIN actions a ON a.node_id = e.source_id
JOIN commands c ON c.action_id = a.node_id
GROUP BY tf.id, tf.name
ORDER BY ms DESC"
target  actions  ms
a       3        638
b       3        337
c       3        241
```

Why each custom command waited:

```console
$ longpole query report.db "
SELECT waiter.key AS action, waited.key AS waited_for, w.cause, e.reason_text AS reason
FROM edges e
JOIN edge_waits w ON w.edge_id = e.id
JOIN nodes waiter ON waiter.id = e.source_id
JOIN nodes waited ON waited.id = e.target_id
WHERE waiter.key GLOB 'custom:*'
ORDER BY waiter.key"
action                waited_for                     cause  reason
custom:build:gen_b.c  link:a::@6890427a1f51a3e7e1df  order  b links a (CMakeLists.txt:40 target_link_libraries); custom command gen_b.c is a command of b
custom:build:gen_c.c  link:a::@6890427a1f51a3e7e1df  order  CMake orders c after a; custom command gen_c.c is a command of c
custom:build:gen_c.c  link:b::@6890427a1f51a3e7e1df  order  c links b (CMakeLists.txt:50 target_link_libraries); custom command gen_c.c is a command of c
```

The critical path is the part worth reading first. It is the longest chain
of actions that had to wait for each other. However many cores the machine
has, the build cannot finish before that chain does. The query in
[`tests/e2e/queries/critical_path.sql`](tests/e2e/queries/critical_path.sql)
finds it. It starts with a comment, so it goes after `--`:

```console
$ longpole query report.db -- "$(cat tests/e2e/queries/critical_path.sql)"
session  chain
build    custom:build:gen_a.c -> compile:a::@6890427a1f51a3e7e1df:build:gen_a.c -> link:a::@6890427a1f51a3e7e1df -> custom:build:gen_b.c -> compile:b::@6890427a1f51a3e7e1df:build:gen_b.c -> link:b::@6890427a1f51a3e7e1df -> custom:build:gen_c.c -> compile:c::@6890427a1f51a3e7e1df:build:gen_c.c -> link:c::@6890427a1f51a3e7e1df
```

`--output-format` is `table` (the default), `json` for a list of objects or
`csv`. The report describes itself: each lookup table lists its values with
a description, and the comments of the schema are in `sqlite_master`.
[docs/schema.md](docs/schema.md) describes every table and has more
queries. The report holds no analysis of its own: the critical path, the
use of the cores and every other total are queries over the graph.

## Plugins

The core of longpole always runs. In `longpole report` it writes the facts
of a build and the execution graph into `report.db`, and adds the waits.
Plugins add to the graph in between. What ships with longpole:

| Part | What it does | How it runs |
|------|--------------|-------------|
| core | write the facts and the execution graph, then add the waits | always, in `report` |
| `clang` | adds the headers each compile read, from Clang's `-ftime-trace` | when selected: `--plugins clang` |

`report` takes `--plugins`, a comma-separated list of glob masks. The
default is empty: no plugin runs, only the core. The masks are read left to
right: a mask adds the plugins it matches, and `-mask` removes the ones it
matches from what was added so far. Write `--plugins=MASKS` when the list
starts with `-`. `report` runs the `enrich` hook of each selected plugin.
When a plugin fails, the report is still written without what the plugin
added, its row in the `plugins` table says why, and the command exits with
1 ([docs/plugins.md](docs/plugins.md#when-a-plugin-fails)).

```sh
longpole report build/.longpole --plugins clang                 # the core and clang
longpole report build/.longpole --plugins "acme.*,-acme.slow"   # every acme plugin but one
```

longpole refuses an empty mask (`a,,b`, a trailing comma or a lone `-`) and
a mask with a `"` or a space inside it. Masks choose only among plugins
outside the core, so a mask that names the core is refused too:

```
$ longpole report build/.longpole --plugins "core.*,clang"
ERROR: --plugins 'core.*,clang': mask 'core.*' matches only ids reserved for the core (core, core.*); --plugins chooses only plugins outside the core
```

The `clang` plugin is installed with longpole and off by default. It reads
the `-ftime-trace` files of Clang and adds the headers each compile read to
the graph in `report.db`. So a compile waits for the command that wrote a
header it read. It needs CMake 4.4 or newer and `-DCMAKE_CXX_FLAGS=-ftime-trace`. See
[docs/plugins/clang.md](docs/plugins/clang.md).

A package can add plugins. It registers them in the entry point group
`longpole.plugins`, and longpole imports a plugin only when a mask selects
it. [docs/plugins.md](docs/plugins.md) says how to write one.

## The store

`longpole store` lists the store: one configure key per configure of the
tree, named by the configure's time, with its operations, oldest first.

```console
$ longpole store build/.longpole
2026-12-26_09-35-19.0631_182231  /tmp/lpd/build  Ninja  4.5.1
  configure                               2 snippets
  build      2026-12-26_09-35-19.740     10 snippets
```

Labels follow the snippet count. `--output-format json` gives the same
listing to a program, which can filter it by label.

The store grows with every build, and only `longpole store prune` deletes
from it. Nothing prunes on its own. Without options, prune keeps the store
at a sane size. It deletes the keys that had no operation for 30 days, and
in every other key it keeps the 20 newest builds. A key is one build tree
with one configuration. A CI runner that rebuilds one tree adds builds to
one key, and a developer who switches branches adds keys; the two rules
cover both.

| Option | Meaning | Default |
|--------|---------|---------|
| `--keep-builds N` | In every key, keep the N newest builds. | `20` |
| `--older-than AGE` | Delete the keys whose newest operation is older than AGE, such as `90d`, `12h` or `30m`. | `30d` |
| `--build REF` | Delete this build: `latest`, `latest~N`, `label:<name>`, its id or a prefix of its UTC start; may be repeated. | none |
| `--key REF` | Delete this whole key: `latest`, `latest~N` or a prefix of it; may be repeated. | none |
| `--output-format` | `text`, or `json` for a program. | `text` |

The rules add up: prune deletes everything that any rule names. So
`--build X` alone deletes build X and also applies the default age and count
rules. A build goes with the test runs and installs that started after it
and before the next build of its key. Configures stay. Prune prints each
path it deleted:

```console
$ longpole store prune build/.longpole --build latest
2026-12-26_09-35-19.0631_182231/build/2026-12-26_09-35-19.740
```

A folder that cannot be deleted, or a key with a `.staging-*` folder, is
named on standard error and makes the exit code 1. A capture writes into
that folder, and a killed one leaves it behind: remove it when no capture
runs.

The store holds the files CMake wrote, unchanged and sorted by configure.
These are the snippets of each configure, build, test run and install, and
the compile traces CMake 4.4 and later copy. A configure adds its content
file and the File API reply the target graph comes from. Next to
them are the list of the tree's tests (from `ctest`) and a manifest per
operation. The manifest holds what is only knowable at capture time: the
hook, the machine, your labels and warnings about files that could not be
copied. The callback
copies and stops. Parsing happens later, in `report`, which puts the
warnings of `capture` into the report. The layout is described in
[docs/store-format.md](docs/store-format.md), and
[docs/graph.md](docs/graph.md) describes the graph the core builds.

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
- The critical path is a lower bound. Waits are modeled on Ninja. These are
  not modeled: the `DEPENDS` of a custom command, the link of a tool that a
  compile waits for under Ninja, and the `DEPENDS` and `FIXTURES` of a test.
  A link reads only the objects of its own target, so it waits for the
  objects of an `OBJECT` library through the target dependency. Makefiles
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
explains how to write a plugin.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
