# Contributing to longpole

Thanks for considering a contribution. This page explains how the code is
written so that a change fits in without a round of style comments.

## Setup and checks

Every check runs in the dev image, `.devcontainer/Dockerfile`. It holds
every tool the tests use: CMake 4.3.6, 4.4.5 and 4.5.1, GCC 12 to 15,
Clang 17 to 21, Ninja, make, ccache, and Python 3.11 and 3.14. The host
needs only Docker and make.

```sh
make image                     # build the image
make check                     # fix what ruff can fix, typecheck, run every test
make test ARGS="-m 'not e2e'"  # the tests without the e2e matrix, under 10 s
make test ARGS="-k chain"      # any pytest arguments
make shell                     # a shell in the container
make down                      # remove the container
```

Put double quotes around `ARGS` and single quotes inside it. The other
way round breaks, because make passes `ARGS` on in double quotes.

On the host, the check targets run in a long-lived container of the
checkout. The first of them starts it, and `make up` starts it alone. If
you rebuild the image, the next target starts a new container from it.
Run `make image` again after a change to the Dockerfile or `uv.lock`. The
container mounts the checkout at the same path, so paths in errors and
diffs are the host's paths. Each worktree gets a container of its own.
VS Code and Codespaces open the same image as a dev container, and there
make runs the checks directly.

pytest runs on all cores and gives each test to the next free worker.
`make check` takes about a minute on 16 cores. A second `make check` or
`make ci` in the same checkout waits for the first on a lock, because it
would double the load.
`make ci` is what CI runs. It changes no file and fails on anything that
`make check` would fix. It also runs the unit tests on Python 3.14, and
the CMake tests outside the e2e matrix on CMake 4.3.6 and 4.4.5. It takes
about a minute and a half on 16 cores.

Tests find their tools by name on `PATH`. A test whose tool is missing
skips, and so does a test whose CMake is older than 4.3. The image sets
`LONGPOLE_REQUIRE_TOOLS=1`, which turns such a skip into a failure, so a
broken image cannot pass. Any value other than empty or `0` counts as on.
Tests outside the e2e matrix use the `cmake` on `PATH`, which in the image
is 4.5.1. `LONGPOLE_CMAKE` selects another one: the executable, its
directory, or a name on `PATH`. For example, in `make shell`:

```sh
LONGPOLE_CMAKE=cmake-4.3.6 uv run pytest -m cmake
```

Optional: `pre-commit install` adds a git hook that runs ruff and pyright. The hook runs on the host, so it needs `uv sync` there.

## Types everywhere

Every parameter, return value, class attribute and module-level variable has a
type annotation. Each module starts with `from __future__ import annotations`.
pyright runs in strict mode and CI fails on any error. Use `Any` only with a
comment that says why nothing narrower works. Interfaces are
`typing.Protocol`; configuration and model objects are
`dataclass(frozen=True, kw_only=True)`.

## Docstrings add, they do not retell

A docstring says what the name, the parameters and the types leave unsaid:
a unit, a guarantee, what has already happened when a call fails, the reason
for a surprising choice. When nothing is left to say, there is no docstring,
in public code too. No check demands one.

One or two sentences is the normal size. A docstring as long as its function
retells the code, so cut it. There are no `Args:`, `Returns:`, `Raises:` or
`Attributes:` sections. Name an exception in the text only when a caller has
to act on it and could not guess it. A field that needs a word gets a comment
on its own line. The one exception is a command function, whose `Args:`
section is the `--help` text of its options.

```python
def read_index(path: Path) -> Index:
    """Read a v1 index file.

    CMake deletes the index after its callbacks finish, so a missing file is
    a real failure and not an empty index.
    """
```

## Simple code

- A value used once stays where it is used. A module-level constant is for a
  value that several places must agree on or whose name explains it, such as
  a compiled regular expression.
- No layer that only passes its arguments on, and no helper, alias or module
  that says no more than its one use.
- One path of execution: a condition chooses a value, then one call uses it.
  Defaults live in the command's signature or in the CMake cache variable.
- No option, field or check for a case nobody has. A change deletes what it
  leaves unused.

## Command-line programs

Every executable module has the same shape so the whole program can run
inside pytest by importing `main` and passing a list of arguments.

```python
def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and turn every outcome into an exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    init_logging()
    try:
        return app.meta(args, exit_on_error=False, print_error=False)
    except Exception as exc:
        log.error("%s", exc, exc_info=log.isEnabledFor(logging.DEBUG))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

This is `longpole/cli.py` verbatim, minus the full docstring.

The rules behind that shape:

- `argv` never contains the program name. `__main__` passes `sys.argv[1:]`
  explicitly; tests pass a list. The `None` branch exists only for the
  console script entry point, which calls `main()` without arguments.
- The command line is parsed by [cyclopts](https://cyclopts.readthedocs.io/).
  One option comes before the command word, `--log-level`, because it is
  the one thing every command shares and it has to take effect before any
  command runs. It belongs to the app's *meta* app, the `launcher` function
  in `cli.py`, which sets the logger level and hands the remaining tokens to
  the app that holds the commands. Nothing exits the process:
  `exit_on_error=False` turns parse errors into exceptions, and
  `result_action="return_int_as_exit_code_else_zero"` makes `--help` and
  `--version` return 0 after printing. Otherwise `main` could not be called
  from a test.
- Each command lives in its own file under `longpole/commands/` and is a
  plain function: its signature is its command line. Parameters before `/`
  are positional arguments, and parameters after `*` are `--options`. The
  annotations give the types, and the defaults make them optional. The
  `Args:` section of its docstring is the help text, and the docstring's
  first paragraphs are the command's description. A command with actions of
  its own (`store prune`) is a cyclopts `App` whose default
  function handles the bare command. Several actions of one command can
  share an option, such as `--output-format` of `store` and `store prune`.
  Such an option is an `Annotated` alias in that command's file, so its
  name and help text are written once. There is no shared configuration
  object and no implicit input. A command gets everything it needs as
  parameters. It does not read environment variables or the working
  directory to fill one in. Every command that reads a store takes
  it as its first argument. `cli.py` registers the commands on the
  module-level `app`.
- A value the user must give is a positional argument without a default.
  An optional value is an `--option` with a real default, such as
  `--older-than 30d` or `--output ./report.db`. No default is `None` meaning "not
  given", so the code works with what it got and has no branch for a
  missing value. An empty list is a value too: a loop over it does
  nothing. An option that can have no real default does not exist.
- Errors are a small hierarchy under `LongpoleError`. Low-level exceptions
  are wrapped at the layer boundary with a message a user can act on. `main`
  does not tell them apart: every exception is one `ERROR:` line on stderr
  and exit code 1, with the traceback added at `--log-level debug`. A
  command that wants another code returns it.
- The module docstring of an entry module is the `--help` output, verbatim.
  A test compares the two, with the help rendered at a fixed width so the
  text does not depend on the terminal. `scripts/sync-cli-help.py`
  regenerates the docstring after a help string changes. When a command or
  an option changes, update `README.md` too.

## Logging and output

Use the standard `logging` module with one logger per module
(`log = logging.getLogger(__name__)`). `main` puts one stderr handler on the
`longpole` logger and the launcher sets its level from `--log-level`. All
log output goes to stderr. Standard output carries only
the result of the command (tables, JSON) because tests and pipes parse it.
The output layer is `longpole/output.py`: `output.stdout(text)` for
results, `output.stderr(text)` for messages to the person at the terminal.
ruff's `T20` rule flags `print` anywhere in the package.

## The report database

`report.db` is a SQLite file, and
[`src/longpole/schema.sql`](src/longpole/schema.sql) creates its tables.
[docs/schema.md](docs/schema.md) describes them and the principles behind
them. A change to the schema follows those principles. In short, a fact is
written once and the graph refers to it. Each list and each enumeration is
a table. Every rule that SQL can state is a constraint of the schema, and
Python does not check it again. Write the comment of a new table or column inside
its `CREATE TABLE`, so a client reads it from `sqlite_master`. Put a new
table after every table it refers to; a test checks the order.

`src/longpole/database.py` is the one module of the package that imports
`sqlite3`. Everything SQLite needs beyond portable SQL is there:

- `create` and `open_read_only` open a report. Every connection switches
  on foreign keys, which SQLite checks only when asked.
- `transaction` and `savepoint` are the only way to group writes. The
  connection runs with `isolation_level=None`, so Python opens no
  transaction by itself.
- `read` runs one statement that may only read, under an authorizer. The
  `query` command and the plugins read through it.
- `IntegrityError` is an alias, so no other module imports `sqlite3`.

The rest of the code writes with `execute` and `executemany` on the
connection, in SQL that avoids what only SQLite has. Parameters are `?`
placeholders with a tuple of values, never named ones, which fewer engines
take. A change of engine should be a change of `database.py` alone. A set operation of the graph,
such as an edge for each source a compile read, is one
`INSERT ... SELECT`. Procedural work stays in Python and writes its rows
with one `executemany`: the grouping of commands into actions, the
schedule, a plugin. The facts, the graph of the core and the schedule each
run in one transaction, and each plugin runs in a savepoint.

## Plugins

How a plugin is written and registered is in [docs/plugins.md](docs/plugins.md).
These are the rules for plugins in this repository.

- The core is no plugin. It is plain code in `src/longpole/core/`, one module
  per step. `pipeline.write_report` runs the steps in a fixed order written
  in code: the facts, `core.build`, the plugins, then `schedule.add_waits`.
  Nothing registers them. A new step is a module and a call in the order.
  When a core step changes what it adds, change its rows in the tables of
  `docs/graph.md` too.
- No plugin runs by default. `clang` ships with longpole and runs only
  when `--plugin` selects it. The ids `core` and `core.*` are reserved for
  longpole itself; the registry ignores an installed package that claims
  one.
- A plugin in this repository, like `clang`, is a package
  under `src/longpole/plugins/`. It is registered in the entry points of
  `pyproject.toml` and chosen by `--plugin`.
- A plugin talks to longpole only through its `EnrichContext`
  (`src/longpole/plugins/api.py`). It reads with SQL through `rows` and
  writes through the methods of the context, which record it as the author
  of what it writes. It never gets the connection, because the schema
  cannot stop a writer from changing what the core wrote. By convention a
  plugin never imports another plugin.
- A plugin runs inside a savepoint. When it fails, everything it wrote is
  rolled back, and its row in `plugins` says why.
- longpole imports a plugin only when `--plugin` selects it, so an installed
  package that is broken cannot hurt a report that does not select it.
  Keep it that way: nothing outside `plugins/registry.py` imports a plugin
  module. `tests/test_registry.py` and `tests/test_clang_plugin.py` check
  it.

## File formats

- `report` writes one file, `report.db`. Its schema is
  `src/longpole/schema.sql`, and `docs/schema.md` describes it.
  `tests/test_database.py` pins its constraints, and `tests/test_report.py`
  checks the rules the writers keep on a built report.
- Every format and protocol stays at version 1 until the first release:
  `STORE_FORMAT_VERSION`, `SCHEMA_VERSION`, `PLUGIN_API_VERSION` and
  `MODULE_PROTOCOL`. Nobody holds data of an older
  layout yet, so a breaking change before the release keeps the number,
  and there is no migration code.
- After the release, a change to `schema.sql` raises `SCHEMA_VERSION`. A
  reader refuses another version.
- The store layout is described in `docs/store-format.md`. Its version is
  `STORE_FORMAT_VERSION` in `longpole/model.py`; `longpole/store.py` is the
  only module that knows the layout. The store holds only what `capture`
  wrote; a report never goes into it.
- The vendored CMake schemas in `src/longpole/cmake/schemas/` are refreshed
  with `scripts/refresh-schemas.sh`, which also records the CMake tag.

## Tests

- Integration tests go through `main`: call `main([...])` with `tmp_path`
  and `capsys`, then assert on the exit code and the captured output. No
  subprocesses for our own code.
- Unit tests cover the parsers, which take a document and return a model
  without touching the file system, and the steps of the report. A test of
  a step writes a hand-made run into a report database in `tmp_path`, runs
  the step and asserts on the rows with SQL.
- Test projects under `tests/projects/` are real CMake projects, configured,
  built and tested with real CMake versions.
- Behaviour of CMake that the documentation does not spell out is pinned
  by a test that records what we observed, with the date and version.
- Mock only at the boundary with the outside world (network, GitHub API).
  Our own modules are cheap to call for real.

Where tests go (a convention):

- `tests/test_<module>.py` for a module or a command.
- `tests/test_core_<step>.py` for a core step, such as
  `test_core_schedule.py` or `test_core_actions.py`. They are driven
  through `tests/support/runs.py` and `tests/support/database.py`.
- `tests/test_clang_*.py` for the `clang` plugin.
- `tests/e2e/` for the end-to-end matrix: one test builds each
  combination of `tests/projects/<name>/case.toml` and compares its outputs
  with the expected files (see "The e2e matrix" below).
- `tests/test_<module>_build.py`, such as `test_records_build.py`, for checks
  on real builds that the expected query answers cannot show.
- `tests/test_cmake_behaviors.py` for observed CMake facts. A new fact gets a
  dated row in `docs/cmake-behaviors.md` and a test there.

Helpers in `tests/support/`:

- `cmake.py`: runs a test project through a given CMake and collects what
  it recorded.
- `isolation.py`: the private home, XDG, CMake config and ccache directories
  every test runs with, and the build settings it drops from the environment.
- `tools.py`: `require_tool`, which finds a tool on `PATH` and skips or fails
  the test when it is missing.
- `captures.py`: a fake build tree and the CMake files of an index, stored
  through the real callback code. `sample_pass` records one index of each
  kind it is given, ten seconds apart.
- `runs.py`: hand-made runs for tests of the facts, the core and the
  plugins, and `sample_run`, a small chain build with its sessions.
- `database.py`: a report database made from a run, with the facts
  (`report_db`) or after the core (`built`), and `rows`, which reads it.
- `text.py`: `normalize`, the text of a tool's output without its line
  breaks and runs of spaces, for assertions with `in`.
- `plugins.py`: `Probe`, an enrich plugin made in the test, and
  `install_plugin`, which installs a test plugin package onto `sys.path`.
- `schemas.py`: checks a document against the vendored CMake schemas.
- `clang.py`: traces and runs for the `clang` plugin tests.
- `capture_stub.py`: a callback that copies an index and its snippets aside.

Marks (registered in `pyproject.toml`, which runs pytest with `--strict-markers`):

- `cmake`: the test needs CMake. When there is no CMake 4.3 or newer, from
  `LONGPOLE_CMAKE` or `PATH`, the test skips, or fails if
  `LONGPOLE_REQUIRE_TOOLS` is on.
- `slow`: the test runs whole builds. Deselect with `-m 'not slow'`.
- `e2e`: one combination of the e2e matrix. Deselect with `-m 'not e2e'`.
- A test that needs a newer CMake line skips itself on `cmake_version_of`, as
  `tests/test_clang_build.py` does for CMake 4.4.

## The e2e matrix

`tests/e2e/test_e2e.py` is one test, parametrized over every combination
of every test project. A combination is a project with one CMake version,
generator and compiler, and its id says so, as in
`chain-cmake4.3.6-ninja-gcc14`. The test copies the project to its own
temp directory and builds it with the CMake module, which the configure
includes through `CMAKE_PROJECT_TOP_LEVEL_INCLUDES`, so the project stays
as written. Then it runs `report` and asks `report.db` the queries of the
case through `longpole query --output-format csv`. It joins the answers as
`-- <name>` blocks, normalizes them and compares them with the expected
file.

The e2e test checks the report with queries and their expected answers,
not with a dump of the whole database. A query states what it checks: the
actions of each target, who reads a file, the order of the critical path.
Its answer leaves out times, sizes and versions, so it is the same on every
run. A query that sorts by time selects no time, and the sleeps of the
launcher keep its order apart (see
[Why the answers are stable](#why-the-answers-are-stable)). The queries
every project can ask are in `tests/e2e/queries/<name>.sql`, each with a
comment that says what it pins. A query of one project only is a
`[query.<name>]` table in its `case.toml`.

### Adding a project

A project is a folder under `tests/projects/` with a plain
`CMakeLists.txt` that a person could build by hand, a `case.toml`, and
the expected files. No Python changes. This is the `case.toml` of
`workflow`, with fewer queries:

```toml
steps = ["configure", "build", "test", "install"]
queries = ["meta", "actions", "edges", "critical_path"]
configure = ["-DINSTALL_SLEEP=0.3"]

[sleep]
"hello.c.o" = 600
"hello" = 300

[[run]]
cmake = ["4.3.6", "4.4.5", "4.5.1"]
generator = ["Ninja", "Unix Makefiles"]
compiler = "gcc-14"
expected = "expected/{generator}.txt"
```

Keys at the top level are defaults for every `[[run]]`. In a run,
`cmake`, `generator` and `compiler` are axes. An axis with a list expands
to one combination per value. `queries` names what each combination asks
`report.db`. `expected` names the file of its expected answers, as a
template relative to the project. A name in `queries` is the project's own
`[query.<name>]`, or else `tests/e2e/queries/<name>.sql`. Several combinations
may share one file. The docstring of `tests/e2e/cases.py` lists every key.
Write the `case.toml`, then run `make update-expected` and read every
new expected file before you commit it.

### Why the answers are stable

Every build runs on one job, and so does CTest. `tests/e2e/launcher.py`
is the compiler and linker launcher of every e2e build. It sleeps the
milliseconds that `[sleep]` gives for the output file of the step, then
runs the real command. So the order of the steps and the critical path
do not depend on how fast the machine compiles. If a list in the report
sorts compiles and links by time, their `[sleep]` values differ by at
least 300 ms. Under load a 100 ms gap let two sources swap places. Some
projects also sleep in their own commands. The tests of `with_tests`
sleep 0.1, 0.6, 0.9 and 0.3 s, at least 200 ms apart. Some custom
commands of `chain` and `fanout` are only 100 ms apart, and they held in
every measured run. If one of them flakes, make the gaps
wider or mask the value. Never lower the number of workers.

The queries select no times, sizes or versions. Two things still change from
run to run, and `tests/e2e/normalize.py` replaces them with placeholders.
They are the paths of the temp directory and the tools, and the File API
hashes in action keys. Its docstring lists the rules and why they are
there.

### Updating expected files

On a mismatch the test fails with a unified diff. It also writes the
actual text next to the expected file as `<stem>.<id>.actual<suffix>`,
which git ignores. A passing run of the combination deletes that file,
and so does `make update-expected`. Compare the two with `diff` or
`code --diff`:

```sh
code --diff tests/projects/chain/expected/ninja.txt \
  tests/projects/chain/expected/ninja.chain-cmake4.3.6-ninja-gcc14.actual.txt
```

When the change is right, `make update-expected` rewrites every expected
file from a new run. That takes about 9 minutes. It runs
`pytest -m e2e --update-expected`, which writes the expected files instead of comparing them. It runs the matrix on
one worker, and `--update-expected` refuses `-n`, so it can see two
combinations that share a file but disagree. To rewrite the files of one
project, run `uv run pytest -m e2e --update-expected -k <project>` in
`make shell`. Read the git diff before you commit.

## Comments and text

A comment explains why, not what; the what is visible in the code and the
docstring. All text in the repository is in English: code, docstrings,
documentation, commit messages, issues.

## Commits

One change per commit, small enough to review in one sitting, and green on
`make check` before it lands. Messages follow Conventional Commits
(`feat:`, `fix:`, `test:`, `docs:`, `ci:`, `chore:`); the body says what
changed and why, not how.
