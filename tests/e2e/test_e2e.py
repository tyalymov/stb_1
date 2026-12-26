"""Build every combination of every test project and compare its outputs with the expected files.

A combination comes from a project's ``case.toml`` (see ``cases.py``). The
test copies the project into its own temp directory, builds it with the
named CMake, generator and compiler while the CMake module records it (see
``recording_options``), and checks what the case asks for:

- ``expected``: ``longpole report`` writes ``report.db``, each query of the
  case runs on it through ``longpole query --output-format csv``, and the
  answers, joined as ``-- <name>`` blocks and normalized (see
  ``normalize.py``), are compared with the expected text file. A mismatch is
  a diff of CSV rows.
- ``report`` and ``perfetto``: ``longpole analyze`` and ``longpole export``,
  normalized as JSON and compared with their expected files.

Builds and tests run on one job, and the launcher (``launcher.py``) sleeps
before the compiles and links the case names, so the order of the steps and
the critical path are the same on every run.

On a mismatch the test fails with the expected path, a unified diff, and the
actual text written next to the expected file as
``<stem>.<id>.actual<suffix>``; a passing run deletes that file.
``--update-expected`` writes the expected files instead; ``conftest.py``
refuses it with ``-n``, so two combinations that share a file but disagree
are caught.

Before comparing, the test checks that the outputs name the CMake version of
the combination, because the queries leave it out and normalizing masks it.
"""

from __future__ import annotations

import csv
import difflib
import io
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never, cast

import pytest

from longpole.cli import main
from longpole.store import Store
from tests.conftest import NOT_PROJECT_FILES, PROJECTS
from tests.e2e import launcher
from tests.e2e.cases import BUILD_TOOLS, CXX_NAMES, Combination, Step, load_cases
from tests.e2e.normalize import normalize, normalize_text
from tests.support.cmake import LONGPOLE, MODULE, CMakeProject, recording_options
from tests.support.tools import require_tool

COMBINATIONS = load_cases(PROJECTS)
LAUNCHER = Path(launcher.__file__)
# Tools CMake finds by itself and writes into the cache; reports name them by path.
CACHED_TOOLS = {
    "CMAKE_AR": "<ar>",
    "CMAKE_RANLIB": "<ranlib>",
    # Scans C++ module sources with Clang. CMake 4.3 finds clang-scan-deps-19
    # in /usr/bin and 4.5 finds clang-scan-deps in /usr/lib/llvm-19/bin.
    "CMAKE_CXX_COMPILER_CLANG_SCAN_DEPS": "<clang-scan-deps>",
}

# Expected file -> (text, combination id) written by --update-expected in this session.
_written: dict[Path, tuple[str, str]] = {}


@dataclass(frozen=True, kw_only=True)
class Tools:
    """The programs one combination runs, as found on ``PATH``, and what Clang prints of itself.

    Attributes:
        cmake: The ``cmake`` of the combination's version, symlinks followed, so
            ``ctest`` next to it is the same release.
        cc: The C compiler; ``None`` for a project that compiles nothing.
        cxx: The C++ compiler of the same family and version.
        clang_resource_dir: What ``clang++ -print-resource-dir`` prints; ``None``
            for GCC and for no compiler. Module scans pass it, and it names the
            Clang version, so placing it lets one expected file serve every Clang.
    """

    cmake: Path
    cc: Path | None
    cxx: Path | None
    clang_resource_dir: Path | None


@dataclass(frozen=True, kw_only=True)
class Layout:
    """Where one combination's files go inside its temp directory.

    Attributes:
        root: The temp directory.
        source: The copy of the project.
        build: The build tree.
        store: The longpole store, given to the CMake module and ``analyze``.
        prefix: The install prefix.
        sleep: The launcher's table of sleeps.
        report: The ``report.db`` the queries read.
    """

    root: Path
    source: Path
    build: Path
    store: Path
    prefix: Path
    sleep: Path
    report: Path

    @classmethod
    def under(cls, root: Path) -> Layout:
        """The layout inside ``root``."""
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
@pytest.mark.parametrize("combination", [pytest.param(c, id=c.id) for c in COMBINATIONS])
def test_e2e(
    combination: Combination,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The normalized outputs of one combination match its expected files."""
    update = bool(request.config.getoption("--update-expected"))
    tools = _tools(combination)
    layout = Layout.under(tmp_path)
    _build(combination, tools, layout, monkeypatch)
    paths = _placeholders(tools, layout)
    outputs: list[tuple[Path, str]] = []
    if combination.expected is not None:
        answers = _answers(combination, layout, capsys)
        outputs.append((combination.expected, normalize_text(answers, paths)))
    if combination.report is not None:
        documents = _documents(combination, combination.report, layout)
        capsys.readouterr()  # the report went to stdout too; a failure shows the diff instead
        _check_cmake_version(combination, _json_cmake_version(documents[0][1]))
        outputs += [(expected, normalize(document, paths)) for expected, document in documents]
    failures = [
        failure
        for expected, text in outputs
        if (failure := _check(expected, text, combination.id, update))
    ]
    if failures:
        pytest.fail("\n\n".join(failures), pytrace=False)


def _tools(combination: Combination) -> Tools:
    """Find every program the combination needs; a missing one skips or fails the test."""
    cmake = require_tool(f"cmake-{combination.cmake}").resolve()
    require_tool(BUILD_TOOLS[combination.generator])
    if combination.launcher is not None:
        require_tool(combination.launcher)
    if combination.compiler is None:
        return Tools(cmake=cmake, cc=None, cxx=None, clang_resource_dir=None)
    family, version = combination.compiler.split("-")
    cc = require_tool(combination.compiler)
    cxx = require_tool(f"{CXX_NAMES[family]}-{version}")
    resource_dir = None
    if family == "clang":
        printed = subprocess.run(
            [cxx, "-print-resource-dir"], check=True, capture_output=True, text=True
        ).stdout
        resource_dir = Path(printed.strip())
    return Tools(cmake=cmake, cc=cc, cxx=cxx, clang_resource_dir=resource_dir)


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
    """Run one step of the case.

    Raises:
        subprocess.CalledProcessError: The step exited non-zero; a test step never raises.
    """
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
    plugins = ["--plugins", combination.plugins] if combination.plugins else []
    capsys.readouterr()
    code = main(["report", str(layout.store), "--output", str(layout.report), *plugins])
    if code != 0:
        message = f"{combination.id}: report exited {code}\n{capsys.readouterr().err}"
        pytest.fail(message, pytrace=False)
    meta = _query(layout.report, "SELECT cmake_version FROM meta", capsys)
    _check_cmake_version(combination, next(csv.DictReader(io.StringIO(meta)))["cmake_version"])
    blocks = [
        f"-- {query.name}\n{_query(layout.report, query.sql, capsys)}\n"
        for query in combination.queries
    ]
    return "".join(blocks)


def _query(report: Path, sql: str, capsys: pytest.CaptureFixture[str]) -> str:
    """The rows of one query as CSV with a header, or a failure with longpole's message."""
    capsys.readouterr()
    # After --, since a query that starts with a comment would read as an option.
    code = main(["query", "--output-format", "csv", "--", str(report), sql])
    captured = capsys.readouterr()
    if code != 0:
        pytest.fail(f"query failed: {captured.err}\n{sql}", pytrace=False)
    return captured.out


def _documents(combination: Combination, report: Path, layout: Layout) -> list[tuple[Path, object]]:
    """Analyze the build and export what the case asks for: (expected path, parsed document)."""
    store = str(layout.store)
    analyze = ["analyze", "--store", store, "--top", "1000", "--output-format", "json"]
    assert main([*analyze, *combination.analyze]) == 0
    where = Store(layout.store)
    outputs: list[tuple[Path, object]] = [
        (report, json.loads(where.report_path(where.find_build()).read_text(encoding="utf-8")))
    ]
    if combination.perfetto is not None:
        trace = layout.root / "trace.json"
        assert main(["export", "--store", store, "--perfetto", str(trace)]) == 0
        outputs.append((combination.perfetto, json.loads(trace.read_text(encoding="utf-8"))))
    return outputs


def _json_cmake_version(report: object) -> object:
    header = cast(dict[str, dict[str, dict[str, object]]], report)["header"]
    return header["tree"]["cmake_version"]


def _check_cmake_version(combination: Combination, recorded: object) -> None:
    """Fail unless the report names the combination's CMake; the expected files leave it out."""
    if recorded != combination.cmake:
        pytest.fail(
            f"{combination.id}: the report was made with CMake {recorded}, "
            f"but the combination asks for {combination.cmake}",
            pytrace=False,
        )


def _placeholders(tools: Tools, layout: Layout) -> dict[Path, str]:
    """Every path a report can hold for this run, with the placeholder it becomes."""
    python = Path(sys.executable)
    paths = {
        layout.root: "<tmp>",
        layout.source: "<src>",
        layout.build: "<build>",
        layout.store: "<store>",
        layout.prefix: "<prefix>",
        Path(os.environ["HOME"]): "<home>",
        LAUNCHER: "<launcher>",
        python: "<python>",
        python.resolve(): "<python>",
        tools.cmake.parent: "<cmake-bin>",
        MODULE: "<module>",
        LONGPOLE: "<longpole>",
    }
    found = [
        (tools.cc, "<cc>"),
        (tools.cxx, "<cxx>"),
        (tools.clang_resource_dir, "<clang-resource-dir>"),
    ]
    found += [(path, CACHED_TOOLS[name]) for name, path in _cached_tools(layout.build).items()]
    for tool, placeholder in found:
        if tool is not None:
            paths[tool] = placeholder
            paths[tool.resolve()] = placeholder
    return paths


def _cached_tools(build: Path) -> dict[str, Path]:
    """The paths of :data:`CACHED_TOOLS` in the build's ``CMakeCache.txt``, those it has."""
    cache = build / "CMakeCache.txt"
    if not cache.is_file():
        return {}
    tools: dict[str, Path] = {}
    for line in cache.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        name = name.partition(":")[0]
        if name in CACHED_TOOLS and value.startswith("/"):
            tools[name] = Path(value)
    return tools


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
