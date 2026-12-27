"""Ask a build tree's cache and its ``ctest`` about the tree.

``capture`` stores the cache's generator, CMake version and source directory in
the ``tree.json`` of each configure key, and turns a failed ``ctest`` listing
into a warning.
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
    generator: str | None
    # The ``ctest`` of the CMake that wrote the cache.
    ctest_command: Path | None
    cmake_version: str | None
    # With symlinks resolved.
    source_dir: str | None


def read_cache(build_dir: Path) -> CacheInfo:
    """Read generator, ``ctest``, CMake version and source directory from ``CMakeCache.txt``.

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
            cmake_version=None,
            source_dir=None,
        )
    entries = _internal_entries(cache.read_text(encoding="utf-8", errors="replace"))
    ctest = entries.get("CMAKE_CTEST_COMMAND")
    parts = [entries.get(f"CMAKE_CACHE_{part}_VERSION") for part in ("MAJOR", "MINOR", "PATCH")]
    version = ".".join(part for part in parts if part) if all(parts) else None
    source = entries.get("CMAKE_HOME_DIRECTORY")
    return CacheInfo(
        generator=entries.get("CMAKE_GENERATOR"),
        ctest_command=Path(ctest) if ctest else None,
        cmake_version=version,
        source_dir=os.path.realpath(source) if source else None,
    )


def _replace_in_strings(value: object, old: tuple[str, ...], new: str) -> object:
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


def ctest_show_only(
    ctest: Path, build_dir: Path, *, store_dir: Path, config: str | None = None
) -> str:
    """List a build tree's tests as ``ctest --show-only=json-v1`` prints them.

    The tree is not given to ``ctest`` itself: called from inside an
    instrumentation callback it waits forever on the lock the running
    indexing holds in ``.cmake/instrumentation/v1``. Instead the
    ``CTestTestfile.cmake`` files (and a top-level ``CTestCustom.cmake``) are
    copied into a temporary tree of the same layout, which has no
    instrumentation, and ``ctest`` lists that. Working directories in the
    answer name the copy, so in every string of the parsed answer its path
    is replaced with ``build_dir``.
    """
    with tempfile.TemporaryDirectory() as scratch:
        mirror = Path(scratch)
        skipped = {build_dir / ".cmake", store_dir.resolve()}
        try:
            for directory, subdirectories, files in os.walk(build_dir):
                subdirectories[:] = [d for d in subdirectories if Path(directory, d) not in skipped]
                wanted = [
                    f
                    for f in files
                    if f == "CTestTestfile.cmake"
                    or (f == "CTestCustom.cmake" and Path(directory) == build_dir)
                ]
                if wanted:
                    target = mirror / Path(directory).relative_to(build_dir)
                    target.mkdir(parents=True, exist_ok=True)
                    for name in wanted:
                        shutil.copy2(Path(directory) / name, target / name)
        except OSError as exc:
            raise CMakeToolError(f"cannot copy the test files: {exc}") from exc
        command = [str(ctest), "--show-only=json-v1", "--test-dir", str(mirror)]
        if config is not None:
            command += ["-C", config]
        timeout = 30
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout, check=False
            )
        except OSError as exc:
            raise CMakeToolError(f"cannot run {ctest}: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise CMakeToolError(f"{' '.join(command)} did not finish within {timeout} s") from exc
        if completed.returncode != 0:
            detail = completed.stderr.strip() or f"exit code {completed.returncode}"
            raise CMakeToolError(f"{' '.join(command)} failed: {detail}")
        # ctest may print the resolved spelling; the longer one first, since it can contain
        # the shorter (/private/var/x holds /var/x).
        spellings = tuple(sorted({str(mirror.resolve()), str(mirror)}, key=len, reverse=True))
    try:
        document: object = json.loads(completed.stdout)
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
