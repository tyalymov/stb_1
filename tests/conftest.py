"""Shared fixtures: which CMake to run, and ready-to-use test projects."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.cmake import (
    CapturedIndex,
    CMakeProject,
    InstrumentationQuery,
    instrumentation_options,
)
from tests.support.tools import require_tool

PROJECTS = Path(__file__).parent / "projects"
# The e2e case and its expected outputs sit in a project's folder but are not part of it.
NOT_PROJECT_FILES = shutil.ignore_patterns("case.toml", "expected", "*.actual.*")

# CMAKE_* and CTEST_* hold defaults for the generator, build type, parallelism,
# launchers, toolchain, install prefix and colours, plus CTest's own switches
# such as CTEST_USE_INSTRUMENTATION. CCACHE_* turns caching off or moves it.
DROPPED_PREFIXES = ("CMAKE_", "CTEST_", "CCACHE_")

DROPPED_NAMES = frozenset(
    {
        # CMake takes the first compiler and its flags from these on configure.
        "CC",
        "CXX",
        "CFLAGS",
        "CXXFLAGS",
        "LDFLAGS",
        # make exports these to its children: under `make check` they carry the
        # caller's -j and jobserver into the builds the tests start.
        "MAKEFLAGS",
        "MFLAGS",
        "MAKELEVEL",
        "GNUMAKEFLAGS",
        # Moves every installed file under another root.
        "DESTDIR",
        # Forces colour codes into compiler and CMake output.
        "CLICOLOR_FORCE",
    }
)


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
    """
    if config.getoption("--update-expected") and config.getoption("numprocesses", None):
        raise pytest.UsageError("--update-expected runs without -n")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test its own home, CMake config and ccache directories, and drop build settings.

    Tests call longpole in-process and CMake through subprocesses that inherit
    ``os.environ``, so the change goes there. Session fixtures run before it:
    ``cmake_version`` only asks ``cmake --version``, which reads no user state;
    ``built_chain`` is function-scoped and builds under the first test that
    asks for it.
    """
    for name in list(os.environ):
        if name in DROPPED_NAMES or name.startswith(DROPPED_PREFIXES):
            monkeypatch.delenv(name)
    home = tmp_path / "isolated" / "home"
    private = {
        "HOME": home,
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_STATE_HOME": home / ".local" / "state",
        # Where CMake looks for user-level instrumentation queries.
        "CMAKE_CONFIG_DIR": home / ".config" / "cmake",
        "CCACHE_DIR": home / ".cache" / "ccache",
    }
    for name, directory in private.items():
        directory.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(directory))


def cmake_version_of(cmake: Path) -> tuple[int, int, int]:
    import subprocess

    output = subprocess.run([str(cmake), "--version"], capture_output=True, text=True, check=True)
    match = re.match(r"cmake version (\d+)\.(\d+)\.(\d+)", output.stdout)
    if match is None:
        raise RuntimeError(f"unexpected `cmake --version` output: {output.stdout!r}")
    return int(match[1]), int(match[2]), int(match[3])


@pytest.fixture(scope="session")
def cmake_binary() -> Path:
    """Symlinks followed, so that the ``ctest`` next to it is of the same release."""
    return require_tool(os.environ.get("LONGPOLE_CMAKE", "cmake")).resolve()


@pytest.fixture(scope="session")
def cmake_version(cmake_binary: Path) -> tuple[int, int, int]:
    return cmake_version_of(cmake_binary)


@pytest.fixture(params=["Ninja", "Unix Makefiles"])
def generator(request: pytest.FixtureRequest) -> str:
    """Each generator that supports instrumentation, one test run per value."""
    name: str = request.param
    return name


def make_project(name: str, tmp_path: Path, cmake: Path, generator: str = "Ninja") -> CMakeProject:
    """Copies the sources, so a test may edit them without touching the checked-in files."""
    source = tmp_path / "source"
    shutil.copytree(PROJECTS / name, source, ignore=NOT_PROJECT_FILES)
    return CMakeProject(
        source_dir=source,
        build_dir=tmp_path / "build",
        cmake=cmake,
        generator=generator,
    )


@pytest.fixture
def chain(tmp_path: Path, cmake_binary: Path, generator: str) -> CMakeProject:
    """The ``chain`` test project: three targets in a strict dependency chain."""
    return make_project("chain", tmp_path, cmake_binary, generator)


@pytest.fixture
def fanout(tmp_path: Path, cmake_binary: Path, generator: str) -> CMakeProject:
    """The ``fanout`` test project: eight independent generated sources, one executable."""
    return make_project("fanout", tmp_path, cmake_binary, generator)


@pytest.fixture
def with_tests(tmp_path: Path, cmake_binary: Path) -> CMakeProject:
    """The ``with_tests`` test project: four ctest tests, one failing, nothing to compile.

    Uses Ninja only; the generator does not matter for a project with no
    languages, and ctest writes test snippets itself.
    """
    return make_project("with_tests", tmp_path, cmake_binary)


@dataclass(frozen=True, kw_only=True)
class BuiltChain:
    project: CMakeProject
    version: tuple[int, int, int]
    # Of ``postCMakeBuild``.
    build_capture: CapturedIndex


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
        project.write_file_api_query()
        project.configure()
        project.build()
        _BUILT_CHAINS[cmake_binary] = BuiltChain(
            project=project,
            version=version,
            build_capture=next(c for c in project.captured() if c.hook == "postCMakeBuild"),
        )
    return _BUILT_CHAINS[cmake_binary]
