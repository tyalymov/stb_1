"""Build every combination of every test project and compare its outputs with the expected files.

See CONTRIBUTING.md, "The e2e matrix".
"""

from __future__ import annotations

import csv
import difflib
import io
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

import pytest

from longpole.cli import main
from tests.conftest import PROJECTS, make_project
from tests.e2e import launcher
from tests.e2e.cases import Combination, Step, load_cases
from tests.support.cmake import CMakeProject, recording_options
from tests.support.tools import require_tool

COMBINATIONS = load_cases(PROJECTS)
LAUNCHER = Path(launcher.__file__)
# Generator name -> the build tool it drives.
BUILD_TOOLS = {"Ninja": "ninja", "Ninja Multi-Config": "ninja", "Unix Makefiles": "make"}
# Compiler family -> the name of its C++ driver; ``gcc-14`` goes with ``g++-14``.
CXX_NAMES = {"gcc": "g++", "clang": "clang++"}

# Expected file -> (text, combination id) written by --update-expected in this session.
_written: dict[Path, tuple[str, str]] = {}


@dataclass(frozen=True, kw_only=True)
class Tools:
    """The programs one combination runs, as found on ``PATH``."""

    # Symlinks followed, so ``ctest`` next to it is the same release.
    cmake: Path
    # None for a project that compiles nothing.
    cc: Path | None
    cxx: Path | None


@pytest.mark.e2e
@pytest.mark.parametrize("combination", [pytest.param(c, id=c.id) for c in COMBINATIONS])
def test_e2e(
    combination: Combination,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    capsys: pytest.CaptureFixture[str],
) -> None:
    update = bool(request.config.getoption("--update-expected"))
    tools = _tools(combination)
    project = make_project(combination.directory.name, tmp_path, tools.cmake, combination.generator)
    _build(combination, tools, project, tmp_path, monkeypatch)
    answers = _answers(combination, tmp_path, capsys)
    answers = answers.replace(str(project.source_dir), "<src>")
    answers = answers.replace(str(project.build_dir), "<build>")
    answers = re.sub(r"::@[0-9a-f]+", "::@<hash>", answers)
    failure = _check(combination.expected, answers, combination.id, update)
    if failure is not None:
        pytest.fail(failure, pytrace=False)


def _tools(combination: Combination) -> Tools:
    cmake = require_tool(f"cmake-{combination.cmake}").resolve()
    require_tool(BUILD_TOOLS[combination.generator])
    if combination.launcher is not None:
        require_tool(combination.launcher)
    if combination.compiler is None:
        return Tools(cmake=cmake, cc=None, cxx=None)
    family, version = combination.compiler.split("-")
    cc = require_tool(combination.compiler)
    cxx = require_tool(f"{CXX_NAMES[family]}-{version}")
    return Tools(cmake=cmake, cc=cc, cxx=cxx)


def _build(
    combination: Combination,
    tools: Tools,
    project: CMakeProject,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run the case's steps, recorded and all on one job."""
    (tmp_path / "sleep.json").write_text(json.dumps(dict(combination.sleep)), encoding="utf-8")
    monkeypatch.setenv("CMAKE_BUILD_PARALLEL_LEVEL", "1")
    monkeypatch.setenv("CTEST_PARALLEL_LEVEL", "1")

    for step in combination.steps:
        try:
            _run_step(step, project, combination, tools, tmp_path)
        except subprocess.CalledProcessError as error:
            if step not in combination.fails:
                # The tool's own output says why; a traceback of the runner would not.
                output = f"{error.stdout or ''}{error.stderr or ''}"
                pytest.fail(f"{combination.id}: {step} failed\n{output}", pytrace=False)
            continue
        if step in combination.fails:
            pytest.fail(
                f"{combination.id}: {step} exited 0, but the case says it fails", pytrace=False
            )


def _run_step(
    step: Step, project: CMakeProject, combination: Combination, tools: Tools, tmp_path: Path
) -> None:
    match step:
        case "configure":
            project.configure(
                *recording_options(tmp_path / "store"),
                *_compiler_options(tools, tmp_path / "sleep.json", combination.launcher),
                *combination.configure,
            )
        case "build":
            project.build("--parallel", "1", *combination.build)
        case "clean":
            project.build("--target", "clean")
        case "test":
            project.run_ctest("--parallel", "1")
        case "install":
            project.install(tmp_path / "prefix")
        case _:
            assert_never(step)


def _compiler_options(tools: Tools, sleep: Path, launcher: str | None) -> list[str]:
    """Pick the compilers and put the sleeping launcher in front of every compile and link.

    A case's own ``launcher`` follows the sleeping one in front of the compiles
    and is named as the case writes it, so the reports do not hold its path.
    """
    if tools.cc is None or tools.cxx is None:
        return []
    sleeper = ";".join([sys.executable, "-S", str(LAUNCHER), str(sleep)])
    compile_launcher = sleeper if launcher is None else f"{sleeper};{launcher}"
    options: list[str] = []
    for language, compiler in (("C", tools.cc), ("CXX", tools.cxx)):
        options += [
            f"-DCMAKE_{language}_COMPILER={compiler}",
            f"-DCMAKE_{language}_COMPILER_LAUNCHER={compile_launcher}",
            f"-DCMAKE_{language}_LINKER_LAUNCHER={sleeper}",
        ]
    return options


def _answers(combination: Combination, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> str:
    """Write ``report.db`` and ask it the case's queries: one ``-- <name>`` block of CSV each."""
    plugins = ["--plugin", combination.plugins] if combination.plugins else []
    report = tmp_path / "report.db"
    capsys.readouterr()
    code = main(["report", str(tmp_path / "store"), "--output", str(report), *plugins])
    if code != 0:
        message = f"{combination.id}: report exited {code}\n{capsys.readouterr().err}"
        pytest.fail(message, pytrace=False)
    meta = _query(report, "SELECT cmake_version FROM meta", capsys)
    _check_cmake_version(combination, next(csv.DictReader(io.StringIO(meta)))["cmake_version"])
    blocks = [
        f"-- {name}\n{_query(report, sql, capsys)}\n" for name, sql in combination.queries.items()
    ]
    return "".join(blocks)


def _query(report: Path, sql: str, capsys: pytest.CaptureFixture[str]) -> str:
    """The rows of one query as CSV with a header, or a failure with longpole's message."""
    capsys.readouterr()
    code = main(["query", "--output-format", "csv", str(report), sql])
    captured = capsys.readouterr()
    if code != 0:
        pytest.fail(f"query failed: {captured.err}\n{sql}", pytrace=False)
    return captured.out


def _check_cmake_version(combination: Combination, recorded: str) -> None:
    """Fail unless the report names the combination's CMake; the expected files leave it out."""
    if recorded != combination.cmake:
        pytest.fail(
            f"{combination.id}: the report was made with CMake {recorded}, "
            f"but the combination asks for {combination.cmake}",
            pytrace=False,
        )


def _check(expected: Path, text: str, combination_id: str, update: bool) -> str | None:
    """Compare ``text`` with the expected file, or write it with ``--update-expected``.

    Returns the failure message, which starts with the expected path, or ``None``.
    """
    actual = expected.with_name(f"{expected.stem}.{combination_id}.actual{expected.suffix}")
    expected.parent.mkdir(parents=True, exist_ok=True)
    if update:
        earlier = _written.get(expected)
        if earlier is not None and earlier[0] != text:
            return f"{expected}: {earlier[1]} and {combination_id} differ; split the file"
        _written[expected] = (text, combination_id)
        expected.write_text(text, encoding="utf-8")
        actual.unlink(missing_ok=True)
        return None
    if not expected.is_file():
        actual.write_text(text, encoding="utf-8")
        return f"{expected}: missing; the actual text is in {actual}"
    current = expected.read_text(encoding="utf-8")
    if current == text:
        actual.unlink(missing_ok=True)
        return None
    actual.write_text(text, encoding="utf-8")
    diff = difflib.unified_diff(
        current.splitlines(keepends=True),
        text.splitlines(keepends=True),
        fromfile=str(expected),
        tofile=str(actual),
    )
    return f"{expected}: differs from {actual}\n{''.join(diff)}"
