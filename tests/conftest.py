"""Shared fixtures: which CMake to run, and ready-to-use test projects."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from longpole.cmake import fileapi
from tests.support.cmake import (
    CapturedIndex,
    CMakeProject,
    InstrumentationQuery,
    instrumentation_options,
)
from tests.support.isolation import isolated_environment
from tests.support.tools import missing_tool, require_tool

PROJECTS = Path(__file__).parent / "projects"
# The e2e case and its expected outputs sit in a project's folder but are not part of it.
NOT_PROJECT_FILES = shutil.ignore_patterns("case.toml", "expected", "*.actual.*")
MINIMUM_VERSION = (4, 3)


def pytest_addoption(parser: pytest.Parser) -> None:
    """``--update-expected``: the e2e test writes its expected files instead of comparing."""
    parser.addoption(
        "--update-expected",
        action="store_true",
        help="e2e: write the normalized outputs as the expected files; run without -n",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Refuse ``--update-expected`` with ``-n``.

    A serial run sees every combination that shares an expected file, so it
    catches two that disagree; xdist workers would overwrite each other.

    Raises:
        pytest.UsageError: Both options were given.
    """
    if config.getoption("--update-expected") and config.getoption("numprocesses", None):
        raise pytest.UsageError("--update-expected runs without -n")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test its own home, CMake config and ccache directories, and drop build settings.

    Tests call longpole in-process and CMake through subprocesses that inherit
    ``os.environ``, so the change goes there. Session fixtures run before it:
    ``cmake_binary`` and ``cmake_version`` only ask ``cmake --version``, which
    reads no user state; ``built_chain`` is function-scoped and builds under
    the first test that asks for it.
    """
    environment = isolated_environment(tmp_path / "isolated", os.environ)
    for name in os.environ.keys() - environment.keys():
        monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)


def _cmake_from_environment() -> Path:
    """Resolve the CMake binary the suite should use, symlinks followed.

    ``LONGPOLE_CMAKE`` names the ``cmake`` executable or its directory; a
    value without a slash is a program on ``PATH``, as in a shell, such as
    ``cmake-4.4.5``. The default is ``cmake``. Following the symlinks puts
    ``ctest`` and the directory :func:`cmake_on_path` adds to ``PATH`` in the
    same release as the binary.
    """
    configured = os.environ.get("LONGPOLE_CMAKE", "cmake")
    if "/" not in configured:
        return require_tool(configured).resolve()
    candidate = Path(configured).expanduser()
    if candidate.is_dir():
        candidate = candidate / "cmake"
    if not candidate.is_file():
        missing_tool(f"LONGPOLE_CMAKE={configured} is not a cmake executable")
    return candidate.resolve()


def cmake_version_of(cmake: Path) -> tuple[int, int, int]:
    """Read ``major.minor.patch`` from ``cmake --version``.

    Raises:
        RuntimeError: The output did not start with ``cmake version X.Y.Z``.
    """
    import subprocess

    output = subprocess.run([str(cmake), "--version"], capture_output=True, text=True, check=True)
    match = re.match(r"cmake version (\d+)\.(\d+)\.(\d+)", output.stdout)
    if match is None:
        raise RuntimeError(f"unexpected `cmake --version` output: {output.stdout!r}")
    return int(match[1]), int(match[2]), int(match[3])


@pytest.fixture(scope="session")
def cmake_binary() -> Path:
    """The CMake executable for this session; skips when none is usable."""
    cmake = _cmake_from_environment()
    version = cmake_version_of(cmake)
    if version[:2] < MINIMUM_VERSION:
        missing_tool(f"cmake {'.'.join(map(str, version))} predates the instrumentation API")
    return cmake


@pytest.fixture
def cmake_on_path(cmake_binary: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the session's CMake first on PATH, which `enable` asks while the tree has no cache."""
    monkeypatch.setenv("PATH", f"{cmake_binary.parent}{os.pathsep}{os.environ.get('PATH', '')}")
    return cmake_binary


@pytest.fixture(scope="session")
def cmake_version(cmake_binary: Path) -> tuple[int, int, int]:
    """Version of :func:`cmake_binary` as a comparable tuple."""
    return cmake_version_of(cmake_binary)


@pytest.fixture(params=["Ninja", "Unix Makefiles"])
def generator(request: pytest.FixtureRequest) -> str:
    """Each generator that supports instrumentation, one test run per value."""
    name: str = request.param
    if name == "Ninja":
        require_tool("ninja")
    return name


def make_project(name: str, tmp_path: Path, cmake: Path, generator: str = "Ninja") -> CMakeProject:
    """Build a :class:`CMakeProject` for one project inside a fresh temp directory.

    The project sources are copied, so a test may edit them without touching
    the checked-in files.
    """
    source = tmp_path / "source"
    shutil.copytree(PROJECTS / name, source, ignore=NOT_PROJECT_FILES)
    return CMakeProject(
        source_dir=source,
        build_dir=tmp_path / "build",
        cmake=cmake,
        generator=generator,
        capture_root=tmp_path / "capture",
    )


@pytest.fixture
def chain(tmp_path: Path, cmake_on_path: Path, generator: str) -> CMakeProject:
    """The ``chain`` test project: three targets in a strict dependency chain."""
    return make_project("chain", tmp_path, cmake_on_path, generator)


@pytest.fixture
def fanout(tmp_path: Path, cmake_on_path: Path, generator: str) -> CMakeProject:
    """The ``fanout`` test project: eight independent generated sources, one executable."""
    return make_project("fanout", tmp_path, cmake_on_path, generator)


@pytest.fixture
def with_tests(tmp_path: Path, cmake_on_path: Path) -> CMakeProject:
    """The ``with_tests`` test project: four ctest tests, one failing, nothing to compile.

    Uses Ninja only; the generator does not matter for a project with no
    languages, and ctest writes test snippets itself.
    """
    return make_project("with_tests", tmp_path, cmake_on_path)


@dataclass(frozen=True, kw_only=True)
class BuiltChain:
    """The ``chain`` project configured and built once with a particular CMake.

    Attributes:
        project: The build tree; still usable for further CMake invocations.
        version: Version of the CMake that built it.
        captures: Indexes the callback saved: ``postGenerate`` then ``postCMakeBuild``.
    """

    project: CMakeProject
    version: tuple[int, int, int]
    captures: tuple[CapturedIndex, ...]

    @property
    def build_capture(self) -> CapturedIndex:
        """The ``postCMakeBuild`` index, which carries the compile, link and custom steps."""
        return next(capture for capture in self.captures if capture.hook == "postCMakeBuild")


_BUILT_CHAINS: dict[Path, BuiltChain] = {}


@pytest.fixture
def built_chain(cmake_binary: Path, tmp_path_factory: pytest.TempPathFactory) -> BuiltChain:
    """The chain project built once per session and shared by read-only tests.

    A full configure and build costs a couple of seconds; tests that only
    parse what CMake wrote share one build instead of repeating it. The File
    API query is in place before configure, so the reply exists too. Tests
    that modify the tree must not use this fixture.
    """
    if cmake_binary not in _BUILT_CHAINS:
        version = cmake_version_of(cmake_binary)
        project = make_project("chain", tmp_path_factory.mktemp("built-chain"), cmake_binary)
        project.write_query(
            InstrumentationQuery(
                hooks=("postGenerate", "postCMakeBuild"),
                callbacks=(project.callback,),
                options=instrumentation_options(version),
            )
        )
        fileapi.write_query(project.build_dir)
        project.configure()
        project.build()
        _BUILT_CHAINS[cmake_binary] = BuiltChain(
            project=project, version=version, captures=tuple(project.captured())
        )
    return _BUILT_CHAINS[cmake_binary]
