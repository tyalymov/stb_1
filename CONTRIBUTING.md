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

Tests find their tools by name on `PATH`, and a missing tool fails the test.
Tests outside the e2e matrix use the `cmake` on `PATH`, which in the image
is 4.5.1. `LONGPOLE_CMAKE` selects another one, by path or by a name on
`PATH`. For example, in `make shell`:

```sh
LONGPOLE_CMAKE=cmake-4.3.6 uv run pytest -m cmake
```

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

`main` in [`src/longpole/cli.py`](src/longpole/cli.py) returns the exit
code, and nothing exits the process, so a test calls it.

- A command is a function in `src/longpole/commands/`, and its signature is
  its command line. It gets everything it needs as parameters. There is no
  shared configuration object, and it does not read environment variables or
  the working directory to fill a parameter in.
- A value the user must give is a positional argument without a default.
  An optional value is an `--option` with a real default, such as
  `--older-than 30d` or `--output ./report.db`. No default is `None` meaning
  "not given", so the code has no branch for a missing value. An empty list
  is a value too. An option that can have no real default does not exist.
- Wrap a low-level exception at the layer boundary in a `LongpoleError` with
  a message the user can act on.
- The module docstring of `cli.py` is the `--help` output, verbatim, and a
  test compares the two. Run `scripts/sync-cli-help.py` after a help string
  changes. When a command or an option changes, update `README.md` too.

## Logging and output

Each module logs through its own `log = logging.getLogger(__name__)`. Do not
`print`: ruff's `T20` rule flags it. Results go to standard output through
`longpole.output`, and messages go to stderr through `logging`.

## The report database

A change to [`schema.sql`](src/longpole/schema.sql) follows the principles in
[docs/schema.md](docs/schema.md). Python does not check again what a
constraint of the schema checks. Only `src/longpole/database.py` imports
`sqlite3`. SQL parameters are `?` placeholders, never named ones.

## Plugins

[docs/plugins.md](docs/plugins.md) says how to write and register a plugin,
and [docs/graph.md](docs/graph.md#stages) how a report is made. The rules for
this repository:

- A new core step is a module in `src/longpole/core/` and a call in
  `pipeline.write_report`. When a core step changes what it adds, change its
  rows in the tables of `docs/graph.md` too.
- Nothing outside `plugins/registry.py` imports a plugin module, so a broken
  plugin cannot hurt a report that does not select it.
  `tests/test_registry.py` and `tests/test_clang_plugin.py` check it.

## File formats

Every format and protocol stays at version 1 until the first release:
`STORE_FORMAT_VERSION`, `SCHEMA_VERSION`, `PLUGIN_API_VERSION` and
`MODULE_PROTOCOL`. A breaking change keeps the number, and there is no
migration code. After the release, a change to `schema.sql` raises
`SCHEMA_VERSION`.

[docs/schema.md](docs/schema.md) describes the report, and
[docs/store-format.md](docs/store-format.md) the store. Only
`src/longpole/store.py` knows the layout of the store.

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
- Mock only at the boundary with the outside world, such as a file system
  that refuses a delete. The tests run CMake for real, and our own modules
  are cheap to call for real.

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

The docstring of each file in `tests/support/` says what the file is for.

Marks (registered in `pyproject.toml`, which runs pytest with `--strict-markers`):

- `cmake`: the test needs CMake.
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
[Why the answers are stable](#why-the-answers-are-stable)). The shared
queries are in `tests/e2e/queries/<name>.sql`, each with a comment that
says what it pins. Every combination asks the ones that `COMMON_QUERIES`
in `tests/e2e/cases.py` lists. The `queries` key of a `case.toml` names
what a combination asks after them. A query of one project only is a
`[query.<name>]` table in that file.

### Adding a project

A project is a folder under `tests/projects/` with a plain
`CMakeLists.txt` that a person could build by hand, a `case.toml`, and
the expected files. No Python changes. This is the `case.toml` of
`workflow`, without its comments and the SQL of its own query:

```toml
steps = ["configure", "build", "test", "install"]
queries = ["install_session"]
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
to one combination per value. `expected` names the file of its expected
answers, as a template relative to the project. Several combinations may
share one file. The docstring of `tests/e2e/cases.py` lists every key.
Write the `case.toml`, then run `make update-expected` and read every
new expected file before you commit it.

### Why the answers are stable

Every build runs on one job, and so does CTest. `tests/e2e/launcher.py`
is the compiler and linker launcher of every e2e build. It sleeps the
milliseconds that `[sleep]` gives for the output file of the step, then
runs the real command. So the order of the steps and the critical path
do not depend on how fast the machine compiles. If a list in the report
sorts compiles and links by time, their `[sleep]` values differ by at
least 300 ms. Under load a 200 ms compile was measured at 402 ms, and a
100 ms gap let two sources swap places. Some projects also sleep in their
own commands, and their `case.toml` and CMake files give the values. Some
custom commands of `chain` and `fanout` are only 100 ms apart, and they
held in every measured run.

pytest runs one worker per core. An e2e build runs on one job and sleeps
most of its time, and one worker per core did not disturb the answers,
also on 16 cores next to 16 busy loops. If a test flakes, make the gaps
wider or mask the value. Never lower the number of workers.

The queries select no times, sizes or versions. Two things still change from
run to run, and `tests/e2e/normalize.py` replaces them with placeholders.
They are the paths of the source and build trees, and the File API
hashes in action keys. Its docstring lists the rules.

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
