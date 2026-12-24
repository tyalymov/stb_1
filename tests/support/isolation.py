"""A private environment for one test, so nothing outside its temp directory steers a build.

CMake, CTest, the compilers and ccache read user-level state from the home
directory and settings from the environment. A developer's machine or a CI
runner may carry either, and a test that inherits them checks that machine
along with longpole.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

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


def isolated_environment(root: Path, inherited: Mapping[str, str]) -> dict[str, str]:
    """Return ``inherited`` minus what steers a build, with the user directories in ``root``.

    The home, XDG, CMake user config (where CMake looks for user-level
    instrumentation queries) and ccache directories exist when this returns.
    """
    home = root / "home"
    private = {
        "HOME": home,
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_STATE_HOME": home / ".local" / "state",
        "CMAKE_CONFIG_DIR": home / ".config" / "cmake",
        "CCACHE_DIR": home / ".cache" / "ccache",
    }
    for directory in private.values():
        directory.mkdir(parents=True, exist_ok=True)
    kept = {
        name: value
        for name, value in inherited.items()
        if name not in DROPPED_NAMES and not name.startswith(DROPPED_PREFIXES)
    }
    return kept | {name: str(path) for name, path in private.items()}
