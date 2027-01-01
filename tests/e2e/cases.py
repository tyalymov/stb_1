"""Read the ``case.toml`` of each test project into the combinations the e2e test runs.

A ``case.toml`` holds defaults at the top level and one ``[[run]]`` table per
group of combinations. ``cmake``, ``generator`` and ``compiler`` are the axes:
each is a string or a list, and a run expands to every combination of them.
The other keys are not axes:

    steps = ["configure", "build"]       # what the test does, in order
    fails = ["build"]                    # steps that must exit non-zero; not `test`:
                                         # ctest's exit code is not checked
    configure = ["-DX=1"]                # extra `cmake` arguments on configure
    build = ["--config", "Release"]      # extra `cmake --build` arguments for build, not clean
    launcher = "ccache"                  # a tool on PATH run after the sleep
    plugins = "clang"                    # `longpole report --plugin`
    queries = ["readers"]                # asked after the common queries
    expected = "expected/{generator}.txt"  # the expected answers to the queries
    [sleep]                              # top level only: ms per output file name
    "gen_a.c.o" = 300
    [query.readers]                      # top level only: a query of this project
    sql = "SELECT ..."

Every run writes ``report.db``, asks it ``COMMON_QUERIES`` and then its own
``queries``, and compares the answers with ``expected``, which is required.
A name is the project's ``[query.<name>]``, or else
``tests/e2e/queries/<name>.sql``.

The ``[sleep]`` values of compiles and links that a list of the report
sorts by time should differ by 300 ms or more: under load a 200 ms compile
was measured at 402 ms, and a 100 ms gap let two sources swap places. The
projects' own sleeps are 100 ms apart in places (the tests of
``with_tests``, the custom commands of ``chain`` and ``fanout``), and they
held in every measured run. If one flakes, widen the gaps or mask the
value; never lower the number of workers.

Expected paths are templates relative to the project. ``{cmake}``,
``{generator}`` and ``{compiler}`` take the id form of the value:
``4.4.5``, ``unix-makefiles``, ``gcc14``.
"""

from __future__ import annotations

import itertools
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Step = Literal["configure", "build", "clean", "test", "install"]
# Generator name -> the build tool it drives.
BUILD_TOOLS = {"Ninja": "ninja", "Ninja Multi-Config": "ninja", "Unix Makefiles": "make"}
# Compiler family -> the name of its C++ driver; ``gcc-14`` goes with ``g++-14``.
CXX_NAMES = {"gcc": "g++", "clang": "clang++"}
COMMON_QUERIES = (
    "actions",
    "artifacts",
    "command_roles",
    "commands",
    "critical_path",
    "edges",
    "files",
    "hosts",
    "meta",
    "plugins",
    "roots",
    "sessions",
    "slowest_custom",
    "slowest_sources",
    "slowest_targets",
    "sources",
    "tests",
    "unattributed",
    "warnings",
)


@dataclass(frozen=True, kw_only=True)
class Combination:
    project: str
    directory: Path
    # A version such as ``4.4.5``; the tool is ``cmake-4.4.5``.
    cmake: str
    generator: str
    # Such as ``gcc-14``; None for a project that compiles nothing.
    compiler: str | None
    steps: tuple[Step, ...]
    fails: frozenset[Step]
    configure: tuple[str, ...]
    build: tuple[str, ...]
    launcher: str | None
    # Empty for none.
    plugins: str
    sleep: Mapping[str, int]
    # Name to SQL, in the order of the answers.
    queries: Mapping[str, str]
    expected: Path

    @property
    def id(self) -> str:
        """``{project}-cmake{cmake}-{generator}[-{compiler}]`` in id form."""
        parts = [self.project, f"cmake{self.cmake}", generator_id(self.generator)]
        if self.compiler is not None:
            parts.append(compiler_id(self.compiler))
        return "-".join(parts)


def generator_id(generator: str) -> str:
    """``Unix Makefiles`` becomes ``unix-makefiles``."""
    return generator.lower().replace(" ", "-")


def compiler_id(compiler: str) -> str:
    """``clang-19`` becomes ``clang19``."""
    return compiler.replace("-", "")


def load_cases(projects: Path) -> list[Combination]:
    """Every combination of every ``<projects>/*/case.toml``, ordered by project."""
    return [
        combination
        for path in sorted(projects.glob("*/case.toml"))
        for combination in _load_case(path)
    ]


def _load_case(path: Path) -> list[Combination]:
    directory = path.parent
    document: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    queries = {
        file.stem: file.read_text(encoding="utf-8")
        for file in Path(__file__).with_name("queries").glob("*.sql")
    }
    queries |= {name: table["sql"] for name, table in document.get("query", {}).items()}
    combinations: list[Combination] = []
    for run in document["run"]:
        settings: dict[str, Any] = document | run
        compilers: list[str | None] = [None]
        if "compiler" in settings:
            compilers = [*_axis(settings["compiler"])]
        for cmake, generator, compiler in itertools.product(
            _axis(settings["cmake"]), _axis(settings["generator"]), compilers
        ):
            expected = settings["expected"].format_map(
                {
                    "cmake": cmake,
                    "generator": generator_id(generator),
                    "compiler": compiler and compiler_id(compiler),
                }
            )
            combinations.append(
                Combination(
                    project=directory.name,
                    directory=directory,
                    cmake=cmake,
                    generator=generator,
                    compiler=compiler,
                    steps=tuple(settings["steps"]),
                    fails=frozenset(settings.get("fails", [])),
                    configure=tuple(settings.get("configure", [])),
                    build=tuple(settings.get("build", [])),
                    launcher=settings.get("launcher"),
                    plugins=settings.get("plugins", ""),
                    sleep=document.get("sleep", {}),
                    queries={
                        name: queries[name]
                        for name in (*COMMON_QUERIES, *settings.get("queries", []))
                    },
                    expected=directory / expected,
                )
            )
    return combinations


def _axis(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else value
