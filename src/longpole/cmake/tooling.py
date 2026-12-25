"""Ask a build tree's cache and its ``ctest`` about the tree.

The cache names the generator and CMake version recorded with each
operation, and the ``ctest`` that lists the tests.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from longpole.errors import CMakeToolError


@dataclass(frozen=True, kw_only=True)
class CacheInfo:
    """The handful of ``CMakeCache.txt`` entries longpole cares about.

    Attributes:
        generator: ``CMAKE_GENERATOR``, e.g. ``Ninja`` or ``Unix Makefiles``.
        ctest_command: ``CMAKE_CTEST_COMMAND``, the ``ctest`` that belongs to it.
        source_dir: ``CMAKE_HOME_DIRECTORY``, the top-level source directory.
        cmake_version: Version of the CMake that wrote the cache, from the
            ``CMAKE_CACHE_*_VERSION`` entries.
    """

    generator: str | None
    ctest_command: Path | None
    source_dir: Path | None
    cmake_version: str | None


def read_cache(build_dir: Path) -> CacheInfo:
    """Read generator, ``ctest``, source directory and CMake version from ``CMakeCache.txt``.

    Only the ``INTERNAL`` entries CMake itself writes are consulted; a tree
    without a cache yields a :class:`CacheInfo` of ``None`` values rather
    than an error, because a callback may legitimately capture before anything
    was configured.
    """
    cache = build_dir / "CMakeCache.txt"
    if not cache.is_file():
        return CacheInfo(
            generator=None,
            ctest_command=None,
            source_dir=None,
            cmake_version=None,
        )
    entries = _internal_entries(cache.read_text(encoding="utf-8", errors="replace"))
    ctest = entries.get("CMAKE_CTEST_COMMAND")
    source = entries.get("CMAKE_HOME_DIRECTORY")
    parts = [entries.get(f"CMAKE_CACHE_{part}_VERSION") for part in ("MAJOR", "MINOR", "PATCH")]
    version = ".".join(part for part in parts if part) if all(parts) else None
    return CacheInfo(
        generator=entries.get("CMAKE_GENERATOR"),
        ctest_command=Path(ctest) if ctest else None,
        source_dir=Path(source) if source else None,
        cmake_version=version,
    )


_UNLISTED_DIRECTORIES = {"CMakeFiles", "Testing"}
"""Directories of a build tree that never hold tests. Dot-directories are skipped too:
``.cmake`` holds the instrumentation lock, and a store may sit under the tree."""


def _is_top_custom(name: str, directory: str, build_dir: Path) -> bool:
    """Whether a file is the build tree's own ``CTestCustom.cmake``."""
    return name == "CTestCustom.cmake" and Path(directory) == build_dir


def _replace_in_strings(value: object, old: tuple[str, ...], new: str) -> object:
    """Replace each ``old`` spelling with ``new`` inside every string of a parsed JSON value."""
    if isinstance(value, str):
        for spelling in old:
            value = value.replace(spelling, new)
        return value
    if isinstance(value, list):
        return [_replace_in_strings(item, old, new) for item in cast(list[object], value)]
    if isinstance(value, dict):
        return {
            key: _replace_in_strings(item, old, new)
            for key, item in cast(dict[str, object], value).items()
        }
    return value


def ctest_show_only(ctest: Path, build_dir: Path, *, timeout: float = 30.0) -> str:
    """List a build tree's tests as ``ctest --show-only=json-v1`` prints them.

    The tree is not given to ``ctest`` itself: called from inside an
    instrumentation callback it waits forever on the lock the running
    indexing holds in ``.cmake/instrumentation/v1``. Instead the
    ``CTestTestfile.cmake`` files (and a top-level ``CTestCustom.cmake``) are
    copied into a temporary tree of the same layout, which has no
    instrumentation, and ``ctest`` lists that. Working directories in the
    answer name the copy, so in every string of the parsed answer its path
    is replaced with ``build_dir``.

    Raises:
        CMakeToolError: ``ctest`` cannot run, fails, times out or prints no JSON.
    """
    with tempfile.TemporaryDirectory() as scratch:
        mirror = Path(scratch)
        for directory, subdirectories, files in os.walk(build_dir):
            subdirectories[:] = [
                d
                for d in subdirectories
                if d not in _UNLISTED_DIRECTORIES and not d.startswith(".")
            ]
            wanted = [
                f
                for f in files
                if f == "CTestTestfile.cmake" or _is_top_custom(f, directory, build_dir)
            ]
            if wanted:
                target = mirror / Path(directory).relative_to(build_dir)
                target.mkdir(parents=True, exist_ok=True)
                for name in wanted:
                    shutil.copy2(Path(directory) / name, target / name)
        listing = _run(ctest, "--show-only=json-v1", "--test-dir", str(mirror), timeout=timeout)
        # ctest may print the resolved spelling; the longer one first, since it can contain
        # the shorter (/private/var/x holds /var/x).
        spellings = tuple(sorted({str(mirror.resolve()), str(mirror)}, key=len, reverse=True))
    try:
        document: object = json.loads(listing)
    except json.JSONDecodeError as exc:
        raise CMakeToolError(f"{ctest} --show-only=json-v1 did not print JSON: {exc}") from exc
    return json.dumps(_replace_in_strings(document, spellings, str(build_dir)), indent=2) + "\n"


def _internal_entries(cache_text: str) -> dict[str, str]:
    """Collect ``NAME:INTERNAL=value`` lines of a cache file."""
    pattern = re.compile(r"^([A-Za-z0-9_-]+):INTERNAL=(.*)$")
    entries: dict[str, str] = {}
    for line in cache_text.splitlines():
        match = pattern.match(line)
        if match:
            entries[match[1]] = match[2]
    return entries


def _run(cmake: Path, *arguments: str, timeout: float) -> str:
    """Run the executable and return its standard output.

    Raises:
        CMakeToolError: The process cannot start, exits non-zero or times out.
    """
    command = [str(cmake), *arguments]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except OSError as exc:
        raise CMakeToolError(f"cannot run {cmake}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CMakeToolError(f"{' '.join(command)} did not finish within {timeout:g} s") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"exit code {completed.returncode}"
        raise CMakeToolError(f"{' '.join(command)} failed: {detail}")
    return completed.stdout
