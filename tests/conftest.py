"""Shared fixtures: which CMake to run, and ready-to-use test projects."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from tests.support.cmake import CMakeProject
from tests.support.tools import require_tool

PROJECTS = Path(__file__).parent / "projects"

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
    ``os.environ``, so the change goes there.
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


@pytest.fixture(params=["Ninja", "Unix Makefiles"])
def generator(request: pytest.FixtureRequest) -> str:
    """Each generator that supports instrumentation, one test run per value."""
    name: str = request.param
    return name


def make_project(name: str, tmp_path: Path, cmake: Path, generator: str = "Ninja") -> CMakeProject:
    """Copies the sources, so a test may edit them without touching the checked-in files."""
    source = tmp_path / "source"
    # The e2e case and its expected outputs sit in a project's folder but are not part of it.
    not_project_files = shutil.ignore_patterns("case.toml", "expected", "*.actual.*")
    shutil.copytree(PROJECTS / name, source, ignore=not_project_files)
    return CMakeProject(
        source_dir=source,
        build_dir=tmp_path / "build",
        cmake=cmake,
        generator=generator,
    )
