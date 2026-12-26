"""Read the ``case.toml`` of each test project into the combinations the e2e test runs.

A ``case.toml`` holds defaults at the top level and one ``[[run]]`` table per
group of combinations. ``cmake``, ``generator`` and ``compiler`` are the axes:
each is a string or a list, and a run expands to every combination of them.
The other keys are single values:

    steps = ["configure", "build"]       # what the test does, in order
    fails = ["build"]                    # steps that must exit non-zero; `test` cannot be one
    configure = ["-DX=1"]                # extra `cmake` arguments on configure
    build = ["--config", "Release"]      # extra `cmake --build` arguments for build, not clean
    launcher = "ccache"                  # a tool on PATH run after the sleep
    label = "clang-plugin"               # tells apart runs with the same axes
    plugins = "clang"                    # `longpole report --plugins`
    queries = ["meta", "readers"]        # what the run asks report.db, in this order
    expected = "expected/{generator}.txt"  # the expected answers to the queries
    analyze = ["--plugins", "clang"]     # extra `longpole analyze` arguments
    report = "expected/cmake{cmake}-{generator}.json"  # the expected analyze JSON
    perfetto = "..."                     # the expected Perfetto trace, with report
    [sleep]                              # top level only: ms per output file name
    "gen_a.c.o" = 300
    [query.readers]                      # top level only: a query of this project
    sql = "SELECT ..."

A run checks ``report.db`` when it has ``expected``, the ``analyze`` JSON when
it has ``report``, or both; it needs one of them. A name in ``queries`` is the
project's own ``[query.<name>]``, or else ``tests/e2e/queries/<name>.sql``.
``expected`` needs at least one query, and a run without ``expected`` sets
``queries = []`` when the top level names some.

The ``[sleep]`` values of compiles and links that a list of the report
sorts by time should differ by 300 ms or more: under load a 200 ms compile
was measured at 402 ms, and a 100 ms gap let two sources swap places. The
projects' own sleeps are 100 ms apart in places (the tests of
``with_tests``, the custom commands of ``chain`` and ``fanout``), and they
held in every measured run. If one flakes, widen the gaps or mask the
value; never lower the number of workers.

Expected paths are templates relative to the project. ``{cmake}``,
``{generator}``, ``{compiler}`` and ``{label}`` take the id form of the
value: ``4.4.5``, ``unix-makefiles``, ``gcc14``. Unknown keys and
placeholders are errors that name the file.
"""

from __future__ import annotations

import itertools
import re
import string
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast, get_args

CASE_FILE = "case.toml"
AXES = ("cmake", "generator", "compiler")
OUTPUTS = ("report", "perfetto", "expected")
RUN_KEYS = frozenset(
    {
        *AXES,
        *OUTPUTS,
        *("steps", "fails", "configure", "build", "launcher", "analyze", "label"),
        *("plugins", "queries"),
    }
)
TOP_KEYS = RUN_KEYS | {"sleep", "run", "query"}
# The queries every project can name; a project's own [query.<name>] comes first.
SHARED_QUERIES = Path(__file__).with_name("queries")
Step = Literal["configure", "build", "clean", "test", "install"]
STEPS: tuple[Step, ...] = get_args(Step)
# Generator name -> the build tool it drives.
BUILD_TOOLS = {"Ninja": "ninja", "Ninja Multi-Config": "ninja", "Unix Makefiles": "make"}
# Compiler family -> the name of its C++ driver; ``gcc-14`` goes with ``g++-14``.
CXX_NAMES = {"gcc": "g++", "clang": "clang++"}
CMAKE_VERSION = re.compile(r"\d+\.\d+\.\d+")
COMPILER = re.compile(rf"({'|'.join(CXX_NAMES)})-\d+")
LABEL = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class CaseError(Exception):
    """A ``case.toml`` that cannot be read; the message starts with the file."""


@dataclass(frozen=True, kw_only=True)
class Query:
    """One question a combination asks its ``report.db``.

    Attributes:
        name: Heads the answer in the expected file, as ``-- <name>``.
        sql: One statement that only reads.
    """

    name: str
    sql: str


@dataclass(frozen=True, kw_only=True)
class Combination:
    """One run of one project: the tools, the steps, and where its expected outputs are.

    Attributes:
        project: Name of the project directory.
        directory: The project directory.
        cmake: CMake version, such as ``4.4.5``; the tool is ``cmake-4.4.5``.
        generator: CMake generator name, such as ``Unix Makefiles``.
        compiler: Compiler tool name, such as ``gcc-14``; ``None`` for a project
            that compiles nothing.
        label: Tells apart runs with the same axes; ``None`` when not needed.
        steps: What the test does, in order.
        fails: The steps that must exit non-zero; the others must succeed.
        configure: Extra arguments for the configure step.
        build: Extra arguments for the build step.
        launcher: A compiler launcher found on ``PATH``, such as ``ccache``,
            that runs the compiles after the sleeping launcher; ``None`` for none.
        analyze: Extra arguments for ``longpole analyze``.
        plugins: The ``--plugins`` value of ``longpole report``; empty for none.
        sleep: Milliseconds the launcher sleeps per output file name.
        queries: What the run asks ``report.db``, in order; empty without ``expected``.
        expected: Expected normalized answers to the queries; ``None`` when the run
            does not write ``report.db``.
        report: Expected normalized ``report.json``; ``None`` when the run does not
            analyze.
        perfetto: Expected normalized Perfetto trace, if the run checks one.
    """

    project: str
    directory: Path
    cmake: str
    generator: str
    compiler: str | None
    label: str | None
    steps: tuple[Step, ...]
    fails: frozenset[Step]
    configure: tuple[str, ...]
    build: tuple[str, ...]
    launcher: str | None
    analyze: tuple[str, ...]
    plugins: str
    sleep: Mapping[str, int]
    queries: tuple[Query, ...]
    expected: Path | None
    report: Path | None
    perfetto: Path | None

    @property
    def id(self) -> str:
        """``{project}-cmake{cmake}-{generator}[-{compiler}][-{label}]`` in id form."""
        parts = [self.project, f"cmake{self.cmake}", generator_id(self.generator)]
        if self.compiler is not None:
            parts.append(compiler_id(self.compiler))
        if self.label is not None:
            parts.append(self.label)
        return "-".join(parts)


def generator_id(generator: str) -> str:
    """``Unix Makefiles`` becomes ``unix-makefiles``."""
    return generator.lower().replace(" ", "-")


def compiler_id(compiler: str) -> str:
    """``clang-19`` becomes ``clang19``."""
    return compiler.replace("-", "")


def load_cases(projects: Path) -> list[Combination]:
    """Every combination of every ``<projects>/*/case.toml``, ordered by project.

    Raises:
        CaseError: A file is invalid, or two combinations share an id.
    """
    combinations = [
        combination
        for path in sorted(projects.glob(f"*/{CASE_FILE}"))
        for combination in load_case(path)
    ]
    seen: set[str] = set()
    for combination in combinations:
        if combination.id in seen:
            raise CaseError(
                f"{combination.directory / CASE_FILE}: id {combination.id} is used twice"
            )
        seen.add(combination.id)
    return combinations


def load_case(path: Path) -> list[Combination]:
    """The combinations one ``case.toml`` describes, in the order of its runs.

    Raises:
        CaseError: The file is not valid TOML or does not follow the format.
    """
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        return _combinations(path.parent, document)
    except (tomllib.TOMLDecodeError, CaseError) as error:
        raise CaseError(f"{path}: {error}") from error


def _combinations(directory: Path, document: dict[str, Any]) -> list[Combination]:
    _refuse_unknown(document, TOP_KEYS, "the top level")
    runs = document.get("run")
    if not isinstance(runs, list) or not runs:
        raise CaseError("needs at least one [[run]]")
    sleep = _sleep(document.get("sleep", {}))
    own_queries = _own_queries(document.get("query", {}))
    defaults = {key: value for key, value in document.items() if key in RUN_KEYS}
    combinations: list[Combination] = []
    for number, run in enumerate(cast(list[object], runs), start=1):
        if not isinstance(run, dict):
            raise CaseError(f"run {number} is not a table")
        settings = cast(dict[str, Any], run)
        try:
            _refuse_unknown(settings, RUN_KEYS, "a run")
            combinations += _expand(directory, defaults | settings, sleep, own_queries)
        except CaseError as error:
            raise CaseError(f"run {number}: {error}") from error
    return combinations


def _expand(
    directory: Path,
    settings: dict[str, Any],
    sleep: Mapping[str, int],
    own_queries: Mapping[str, str],
) -> list[Combination]:
    cmakes = _axis(settings, "cmake", CMAKE_VERSION.fullmatch)
    generators = _axis(settings, "generator", lambda value: value in BUILD_TOOLS)
    compilers: list[str | None] = [None]
    if "compiler" in settings:
        compilers = [*_axis(settings, "compiler", COMPILER.fullmatch)]
    label = _optional_string(settings, "label")
    if label is not None and not LABEL.fullmatch(label):
        raise CaseError(f"label {label!r} must be lowercase words joined by dashes")
    step_names = _strings(settings, "steps")
    if not step_names:
        raise CaseError("steps must name at least one step")
    if unknown := sorted(set(step_names) - set(STEPS)):
        raise CaseError(f"unknown steps {unknown}; known: {sorted(STEPS)}")
    steps = cast(tuple[Step, ...], step_names)
    failing = frozenset(_strings(settings, "fails"))
    if stray := sorted(failing - set(steps)):
        raise CaseError(f"fails names {stray}, which are not in steps")
    if "test" in failing:
        raise CaseError("fails cannot name test: ctest's exit code is not checked")
    fails = cast(frozenset[Step], failing)
    configure, analyze = _strings(settings, "configure"), _strings(settings, "analyze")
    build = _strings(settings, "build")
    launcher = _optional_string(settings, "launcher")
    plugins = _optional_string(settings, "plugins") or ""
    names = _strings(settings, "queries")
    if twice := sorted({name for name in names if names.count(name) > 1}):
        raise CaseError(f"queries names {twice} more than once")
    queries = tuple(_query(name, own_queries) for name in names)
    expected = _optional_string(settings, "expected")
    report = _optional_string(settings, "report")
    perfetto = _optional_string(settings, "perfetto")
    if expected is None and report is None:
        raise CaseError("needs expected, report or both")
    if (expected is None) != (not queries):
        raise CaseError("expected and a non-empty queries go together")
    if perfetto is not None and report is None:
        raise CaseError("perfetto needs report")

    combinations: list[Combination] = []
    for cmake, generator, compiler in itertools.product(cmakes, generators, compilers):
        values = {
            "cmake": cmake,
            "generator": generator_id(generator),
            "compiler": None if compiler is None else compiler_id(compiler),
            "label": label,
        }
        combinations.append(
            Combination(
                project=directory.name,
                directory=directory,
                cmake=cmake,
                generator=generator,
                compiler=compiler,
                label=label,
                steps=steps,
                fails=fails,
                configure=configure,
                build=build,
                launcher=launcher,
                analyze=analyze,
                plugins=plugins,
                sleep=sleep,
                queries=queries,
                expected=_path(directory, expected, values),
                report=_path(directory, report, values),
                perfetto=_path(directory, perfetto, values),
            )
        )
    return combinations


def _path(directory: Path, template: str | None, values: dict[str, str | None]) -> Path | None:
    return None if template is None else directory / _fill(template, values)


def _fill(template: str, values: dict[str, str | None]) -> str:
    """Put the id forms into a path template; a placeholder without a value is an error."""
    for _, field, _, _ in string.Formatter().parse(template):
        if field is None:
            continue
        if field not in values:
            raise CaseError(f"unknown placeholder {{{field}}} in {template!r}")
        if values[field] is None:
            raise CaseError(f"{{{field}}} in {template!r}, but the run has no {field}")
    return template.format_map(values)


def _refuse_unknown(table: dict[str, Any], known: frozenset[str], where: str) -> None:
    if unknown := sorted(set(table) - known):
        raise CaseError(f"unknown keys {unknown} at {where}; known: {sorted(known)}")


def _axis(settings: dict[str, Any], key: str, valid: Callable[[str], object]) -> tuple[str, ...]:
    """A string or a non-empty list of strings, each accepted by ``valid``."""
    value = settings.get(key)
    if value is None:
        raise CaseError(f"{key} is required")
    values = (value,) if isinstance(value, str) else _strings(settings, key)
    if not values:
        raise CaseError(f"{key} must not be an empty list")
    if bad := [item for item in values if not valid(item)]:
        raise CaseError(f"bad {key} {bad}")
    return values


def _strings(settings: dict[str, Any], key: str) -> tuple[str, ...]:
    """An optional list of strings; absent means empty."""
    value = settings.get(key, [])
    if not isinstance(value, list):
        raise CaseError(f"{key} must be a list of strings")
    items = cast(list[object], value)
    strings = tuple(item for item in items if isinstance(item, str))
    if len(strings) != len(items):
        raise CaseError(f"{key} must be a list of strings")
    return strings


def _optional_string(settings: dict[str, Any], key: str) -> str | None:
    value = settings.get(key)
    if value is not None and not isinstance(value, str):
        raise CaseError(f"{key} must be a string")
    return value


def _own_queries(value: object) -> dict[str, str]:
    """The ``[query.<name>]`` tables: name to SQL."""
    if not isinstance(value, dict):
        raise CaseError("query must be a table of [query.<name>] tables")
    queries: dict[str, str] = {}
    for name, table in cast(dict[str, object], value).items():
        if not isinstance(table, dict):
            raise CaseError(f"query.{name} must be a table")
        settings = cast(dict[str, Any], table)
        _refuse_unknown(settings, frozenset({"sql"}), f"query.{name}")
        sql = _optional_string(settings, "sql")
        if not sql:
            raise CaseError(f"query.{name} needs sql")
        queries[name] = sql
    return queries


def _query(name: str, own_queries: Mapping[str, str]) -> Query:
    """The project's own query of that name, or else the shared one."""
    if name in own_queries:
        return Query(name=name, sql=own_queries[name])
    shared = SHARED_QUERIES / f"{name}.sql"
    if not shared.is_file():
        known = sorted({*own_queries, *(path.stem for path in SHARED_QUERIES.glob("*.sql"))})
        raise CaseError(f"unknown query {name!r}; known: {known}")
    return Query(name=name, sql=shared.read_text(encoding="utf-8"))


def _sleep(value: object) -> Mapping[str, int]:
    """The ``[sleep]`` table: output file name to whole milliseconds."""
    if not isinstance(value, dict):
        raise CaseError("sleep must be a table")
    table = cast(dict[str, object], value)
    sleep = {
        name: ms
        for name, ms in table.items()
        if isinstance(ms, int) and not isinstance(ms, bool) and ms >= 0
    }
    if len(sleep) != len(table):
        raise CaseError("sleep values must be whole milliseconds, 0 or more")
    return sleep
