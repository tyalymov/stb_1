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

Optional: `pre-commit install` adds a git hook that runs ruff, pydoclint
and pyright. The hook runs on the host, so it needs `uv sync` there.

## Types everywhere

Every parameter, return value, class attribute and module-level variable has a
type annotation. Each module starts with `from __future__ import annotations`.
pyright runs in strict mode and CI fails on any error. Use `Any` only with a
comment that says why nothing narrower works. Interfaces are
`typing.Protocol`; configuration and model objects are
`dataclass(frozen=True, kw_only=True)`.

## Docstrings with a contract

Every function and class has a docstring, public or private. It covers three
things:

1. What the function does, in one or two sentences.
2. The contract: what is guaranteed on success, and under which conditions
   which exception is raised and what has already happened by then (for
   example whether anything was written to disk).
3. The exceptions it raises, in a `Raises:` section.

Arguments and the return value are not listed: names and type hints carry
them, and anything they do not say goes into the description. The one
exception is a command function, whose `Args:` section is the `--help` text
of its options. ruff checks that every docstring is there and well formed.

```python
def read_index(path: Path) -> Index:
    """Read a CMake instrumentation index file.

    Succeeds only if the file is a well-formed v1 index; nothing is cached or
    modified on disk. Snippet paths inside are returned as written, relative
    to ``index.data_dir``.

    Raises:
        IndexFormatError: The file is not JSON, or its ``version`` is not a
            supported v1 minor.
        FileNotFoundError: ``path`` does not exist. CMake deletes the index
            after callbacks finish, so a late read is a real failure.
    """
```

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
  are positional arguments, parameters after `*` are `--options`, the
  annotations give the types, the defaults make them optional, and the
  `Args:` section of its docstring is the help text, with the docstring's
  first paragraphs as the command's description. A command with actions of
  its own (`store show`/`prune`) is a cyclopts `App` whose default
  function handles the bare command. Options several commands share, such
  as `--store` and `--output-format`, are `Annotated` aliases in
  `commands/options.py`, so their names and help text are written once and
  each command that takes one says so in its signature. There is no shared
  configuration object and no implicit input: a command gets everything it
  needs as parameters, and does not read environment variables or the
  working directory to fill one in. `--store` defaults to a fixed relative
  path, `.longpole`, for local work; a CI action passes it explicitly.
  `capture` takes the store as its first argument instead, since the
  callback always names it. `cli.py` registers the commands on the
  module-level `app`.
- Errors are a small hierarchy under `LongpoleError`. Low-level exceptions
  are wrapped at the layer boundary with a message a user can act on. `main`
  does not tell them apart: every exception is one `ERROR:` line on stderr
  and exit code 1, with the traceback added at `--log-level debug`. A
  command that wants another code returns it.
- The module docstring of an entry module is the `--help` output, verbatim.
  A test compares the two, with the help rendered at a fixed width so the
  text does not depend on the terminal; `scripts/sync-cli-help.py`
  regenerates the docstring after a help string changes. When a command or
  an option changes, update the command list in `README.md` too.

## Logging and output

Use the standard `logging` module with one logger per module
(`log = logging.getLogger(__name__)`). `main` puts one stderr handler on the
`longpole` logger and the launcher sets its level from `--log-level`; all
log output goes to stderr. Standard output carries only
the result of the command (tables, JSON) because tests and pipes parse it.
The output layer is `longpole/output.py`: `output.stdout(text)` for
results, `output.stderr(text)` for messages to the person at the terminal.
ruff's `T20` rule flags `print` anywhere in the package.

## Plugins

How a plugin is written and registered is in [docs/plugins.md](docs/plugins.md).
These are the rules for plugins in this repository.

- The core is no plugin. It is plain code in `src/longpole/core/`, one module
  per step: the graph steps in `core/graph/`, the analysis steps in
  `core/analysis/`. `analyze` calls them in a fixed order written in code, and
  nothing registers them. A new step is a module and a call in the order.
- The built-in exporters are the only built-in plugins. Each is
  `src/longpole/plugins/core_<name>.py` that exposes `PLUGIN`. They are
  listed as literal `EntryPoint`s in `registry.BUILTIN`, so that importing
  the registry imports no plugin. They are always loaded, and `--plugins`
  does not select them. The ids `core` and `core.*` are reserved for them;
  the registry ignores an installed package that claims one.
- A plugin in this repository that is not built in, like `clang`, is a package
  under `src/longpole/plugins/`. It is registered in the entry points of
  `pyproject.toml` and chosen by a mask.
- A plugin talks to longpole only through its context. By convention a plugin
  never imports another plugin. Drawing code that several plugins share goes
  into `longpole/tables.py` or `longpole/markdown.py`.
- A plugin fills the model through its `enrich` hook and writes no section
  of the report. When a core step changes what it adds, change its row in
  the core steps tables of `docs/graph.md` too.
- Keep imports cheap. A selected plugin is imported by every command that
  selects it, even one whose hook it does not have. Do not import `networkx`
  or `rich` at module level in a plugin. Only `longpole/graph.py` imports
  `networkx`, and only `longpole/analyze.py` and the `analyze` command import
  that module, the command inside its function (by convention).
  `tests/test_registry.py::test_choosing_the_built_ins_imports_no_heavy_module`
  checks the built-ins for `networkx`, and
  `tests/test_clang_plugin.py::test_importing_the_plugin_stays_cheap` checks
  `clang` for `networkx`.

## File formats

- The one file the stages write is `report.json`. It has a schema,
  `src/longpole/schemas/report.schema.json`, and a page,
  `docs/report-format.md`. `tests/test_report_format.py` validates what the
  writer produces against the schema, so the two cannot drift apart. What
  `analyze` builds in memory, the run and the graph, is described for plugin
  authors in `docs/graph.md`.
- Every format and protocol stays at version 1 until the first release:
  `STORE_FORMAT_VERSION`, `REPORT_FORMAT_VERSION`, the section versions,
  `PLUGIN_API_VERSION` and `MODULE_PROTOCOL`. Nobody holds data of an older
  layout yet, so a breaking change before the release keeps the number.
- After the release, a change to the envelope of the report raises
  `REPORT_FORMAT_VERSION`. Change the schema and the page in the same commit.
  A reader refuses another version.
- The `version` of a core section changes on its own, when the shape of that
  section's `data` changes. `report.schema.json` changes with it.
- The store layout is described in `docs/store-format.md`. Its version is
  `STORE_FORMAT_VERSION` in `longpole/model.py`; `longpole/store.py` is the
  only module that knows the layout.
- The vendored CMake schemas in `src/longpole/cmake/schemas/` are refreshed
  with `scripts/refresh-schemas.sh`, which also records the CMake tag.

## Tests

- Integration tests go through `main`: call `main([...])` with `tmp_path`
  and `capsys`, then assert on the exit code and the captured output. No
  subprocesses for our own code.
- Unit tests cover the pure functions: section steps and parsers take a model
  and return a result, without touching the file system.
- Test projects under `tests/projects/` are real CMake projects, configured,
  built and tested with real CMake versions.
- Behaviour of CMake that the documentation does not spell out is pinned
  by a test that records what we observed, with the date and version.
- Mock only at the boundary with the outside world (network, GitHub API).
  Our own modules are cheap to call for real.

Where tests go (a convention):

- `tests/test_<module>.py` for a module or a command.
- `tests/test_core_<step>.py` for a core step, such as
  `test_core_schedule.py` or `test_core_graph_actions.py`, and for a built-in
  exporter, such as `test_core_terminal.py`. They are driven through
  `tests/support/reports.py` and `tests/support/runs.py`.
- `tests/test_clang_*.py` for the `clang` plugin.
- `tests/e2e/` for the end-to-end matrix: one test builds each
  combination of `tests/projects/<name>/case.toml` and compares its outputs
  with the expected files (see "The e2e matrix" below).
- `tests/test_<module>_build.py`, such as `test_records_build.py`, for checks
  on real builds that the expected reports cannot show.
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
  through the real callback code; `sample_pass` records a whole pass.
- `runs.py`: hand-made runs for tests of the core and the plugins, and
  `analysed`, which runs the core and the chosen plugins over one in memory
  and keeps the graph.
- `reports.py`: a sample run analyzed in memory, for tests of the core
  sections and of the exporters.
- `plugins.py`: `Probe`, an enrich plugin made in the test, and
  `install_plugin`, which installs a test plugin package onto `sys.path`.
- `schemas.py`: checks a document against the published schemas and the
  vendored CMake ones.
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
as written. Then it runs `analyze` and the exports, normalizes the outputs
and compares each with its expected file.

### Adding a project

A project is a folder under `tests/projects/` with a plain
`CMakeLists.txt` that a person could build by hand, a `case.toml`, and
the expected files. No Python changes. This is the `case.toml` of
`workflow`:

```toml
steps = ["configure", "build", "test", "install"]
configure = ["-DINSTALL_SLEEP=0.3"]

[sleep]
"hello.c.o" = 600
"hello" = 300

[[run]]
cmake = ["4.3.6", "4.4.5", "4.5.1"]
generator = ["Ninja", "Unix Makefiles"]
compiler = "gcc-14"
report = "expected/{generator}.json"
```

Keys at the top level are defaults for every `[[run]]`. In a run,
`cmake`, `generator` and `compiler` are axes. An axis with a list expands
to one combination per value. `report` names the expected report of each
combination, as a template relative to the project. Several combinations
may share one file. The docstring of `tests/e2e/cases.py` lists every key.
Write the `case.toml`, then run `make update-expected` and read every
new expected file before you commit it.

### Why the reports are stable

Every build runs on one job, and so does CTest. `tests/e2e/launcher.py`
is the compiler and linker launcher of every e2e build. It sleeps the
milliseconds that `[sleep]` gives for the output file of the step, then
runs the real command. So the order of the steps and the critical path
do not depend on how fast the machine compiles. If a list in the report
sorts compiles and links by time, their `[sleep]` values differ by at
least 300 ms. Under load a 100 ms gap let two sources swap places. Some
projects also sleep in their own commands, and some of those sleeps are
only 100 ms apart. The tests of `with_tests` sleep 0.1, 0.3, 0.5 and
0.2 s, and some custom commands of `chain` and `fanout` are 0.1 s apart.
They held in every measured run. If one of them flakes, make the gaps
wider or mask the value. Never lower the number of workers.
`tests/e2e/normalize.py` then replaces what changes from run to run with
placeholders, such as paths, times, sizes and versions. Its
docstring lists every rule and why it is there.

### Updating expected files

On a mismatch the test fails with a unified diff. It also writes the
actual text next to the expected file as `<stem>.<id>.actual<suffix>`,
which git ignores. A passing run of the combination deletes that file,
and so does `make update-expected`. Compare the two with `diff` or
`code --diff`:

```sh
code --diff tests/projects/chain/expected/ninja.json \
  tests/projects/chain/expected/ninja.chain-cmake4.3.6-ninja-gcc14.actual.json
```

When the change is right, `make update-expected` rewrites every expected
file from a new run. It runs the matrix on one worker, so it can see two
combinations that share a file but disagree. That takes about 9 minutes.
Read the git diff before you commit.

## Comments and text

A comment explains why, not what; the what is visible in the code and the
docstring. All text in the repository is in English: code, docstrings,
documentation, commit messages, issues.

## Commits

One change per commit, small enough to review in one sitting, and green on
`make check` before it lands. Messages follow Conventional Commits
(`feat:`, `fix:`, `test:`, `docs:`, `ci:`, `chore:`); the body says what
changed and why, not how.
