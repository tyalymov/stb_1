"""Build every combination of every test project and compare its outputs with the expected files.

A combination comes from a project's ``case.toml`` (see ``cases.py``). The
test copies the project into its own temp directory, builds it with the
named CMake, generator and compiler while the CMake module records it (see
``recording_options``). Then ``longpole report`` writes ``report.db``, each
query of the case runs on it through ``longpole query --output-format csv``,
and the answers, joined as ``-- <name>`` blocks and normalized (see
``normalize.py``), are compared with the expected text file. A mismatch is a
diff of CSV rows.

Builds and tests run on one job, and the launcher (``launcher.py``) sleeps
before the compiles and links the case names, so the order of the steps and
the critical path are the same on every run.

On a mismatch the test fails with the expected path, a unified diff, and the
actual text written next to the expected file as
``<stem>.<id>.actual<suffix>``; a passing run deletes that file.
``--update-expected`` writes the expected files instead; ``conftest.py``
refuses it with ``-n``, so two combinations that share a file but disagree
are caught.

Before comparing, the test checks that ``meta`` names the CMake version of the
combination, because the queries leave it out.
"""

from __future__ import annotations

import csv
import difflib
import io
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

import pytest

from longpole.cli import main
from tests.conftest import NOT_PROJECT_FILES, PROJECTS
from tests.e2e import launcher
from tests.e2e.cases import BUILD_TOOLS, CXX_NAMES, Combination, Step, load_cases
from tests.e2e.normalize import normalize_text
from tests.support.cmake import CMakeProject, recording_options
from tests.support.tools import require_tool

COMBINATIONS = load_cases(PROJECTS)
LAUNCHER = Path(launcher.__file__)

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


@dataclass(frozen=True, kw_only=True)
class Layout:
    """Where one combination's files go inside its temp directory."""

    root: Path
    source: Path
    build: Path
    store: Path
    prefix: Path
    # The launcher's table of sleeps.
    sleep: Path
    report: Path

    @classmethod
    def under(cls, root: Path) -> Layout:
        return cls(
            root=root,
            source=root / "src",
            build=root / "build",
            store=root / "store",
            prefix=root / "prefix",
            sleep=root / "sleep.json",
            report=root / "report.db",
        )


@pytest.mark.e2e
@pytest.mark.slow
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
    layout = Layout.under(tmp_path)
    _build(combination, tools, layout, monkeypatch)
    paths = {layout.source: "<src>", layout.build: "<build>"}
    answers = normalize_text(_answers(combination, layout, capsys), paths)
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
    combination: Combination, tools: Tools, layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy the project and run the case's steps, recorded and all on one job."""
    shutil.copytree(
        combination.directory,
        layout.source,
        ignore=NOT_PROJECT_FILES,
    )
    layout.sleep.write_text(json.dumps(dict(combination.sleep)), encoding="utf-8")
    monkeypatch.setenv("CMAKE_BUILD_PARALLEL_LEVEL", "1")
    monkeypatch.setenv("CTEST_PARALLEL_LEVEL", "1")

    project = CMakeProject(
        source_dir=layout.source,
        build_dir=layout.build,
        cmake=tools.cmake,
        generator=combination.generator,
        # The runner never installs the callback stub that writes here:
        # the CMake module registers longpole, and the store gets the data.
        capture_root=layout.root / "capture",
    )
    for step in combination.steps:
        try:
            _run_step(step, project, combination, tools, layout)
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
    step: Step, project: CMakeProject, combination: Combination, tools: Tools, layout: Layout
) -> None:
    match step:
        case "configure":
            project.configure(
                *recording_options(layout.store),
                *_compiler_options(tools, layout, combination.launcher),
                *combination.configure,
            )
        case "build":
            project.build("--parallel", "1", *combination.build)
        case "clean":
            project.build("--target", "clean")
        case "test":
            project.run_ctest("--parallel", "1")
        case "install":
            project.install(layout.prefix)
        case _:
            assert_never(step)


def _compiler_options(tools: Tools, layout: Layout, launcher: str | None) -> list[str]:
    """Pick the compilers and put the sleeping launcher in front of every compile and link.

    A case's own ``launcher`` follows the sleeping one in front of the compiles
    and is named as the case writes it, so the reports do not hold its path.
    """
    if tools.cc is None or tools.cxx is None:
        return []
    sleeper = ";".join([sys.executable, "-S", str(LAUNCHER), str(layout.sleep)])
    compile_launcher = sleeper if launcher is None else f"{sleeper};{launcher}"
    options: list[str] = []
    for language, compiler in (("C", tools.cc), ("CXX", tools.cxx)):
        options += [
            f"-DCMAKE_{language}_COMPILER={compiler}",
            f"-DCMAKE_{language}_COMPILER_LAUNCHER={compile_launcher}",
            f"-DCMAKE_{language}_LINKER_LAUNCHER={sleeper}",
        ]
    return options


def _answers(combination: Combination, layout: Layout, capsys: pytest.CaptureFixture[str]) -> str:
    """Write ``report.db`` and ask it the case's queries: one ``-- <name>`` block of CSV each."""
    plugins = ["--plugin", combination.plugins] if combination.plugins else []
    capsys.readouterr()
    code = main(["report", str(layout.store), "--output", str(layout.report), *plugins])
    if code != 0:
        message = f"{combination.id}: report exited {code}\n{capsys.readouterr().err}"
        pytest.fail(message, pytrace=False)
    meta = _query(layout.report, "SELECT cmake_version FROM meta", capsys)
    _check_cmake_version(combination, next(csv.DictReader(io.StringIO(meta)))["cmake_version"])
    blocks = [
        f"-- {name}\n{_query(layout.report, sql, capsys)}\n"
        for name, sql in combination.queries.items()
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
