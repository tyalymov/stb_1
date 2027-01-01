"""Ask a build tree's cache and its ``ctest`` about the tree."""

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
    # None under a multi-config generator, which ignores ``CMAKE_BUILD_TYPE``.
    build_type: str | None
    multi_config: bool


def read_cache(build_dir: Path) -> CacheInfo:
    """A missing ``CMakeCache.txt`` reads as an empty one."""
    cache = build_dir / "CMakeCache.txt"
    text = cache.read_text(encoding="utf-8", errors="replace") if cache.is_file() else ""
    lines = re.finditer(r"^([A-Za-z0-9_-]+):[A-Z]+=(.*)$", text, re.MULTILINE)
    entries = {match[1]: match[2] for match in lines}
    ctest = entries.get("CMAKE_CTEST_COMMAND")
    parts = [entries.get(f"CMAKE_CACHE_{part}_VERSION") for part in ("MAJOR", "MINOR", "PATCH")]
    version = ".".join(part for part in parts if part) if all(parts) else None
    source = entries.get("CMAKE_HOME_DIRECTORY")
    generator = entries.get("CMAKE_GENERATOR")
    # longpole.cmake refuses the other multi-config generators. A project or a preset can set
    # CMAKE_CONFIGURATION_TYPES under any generator, so that entry does not tell.
    multi_config = generator == "Ninja Multi-Config"
    return CacheInfo(
        generator=generator,
        ctest_command=Path(ctest) if ctest else None,
        cmake_version=version,
        source_dir=os.path.realpath(source) if source else None,
        build_type=None if multi_config else entries.get("CMAKE_BUILD_TYPE") or None,
        multi_config=multi_config,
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
    """``ctest`` lists a copy of the tree's test files; the answer still names ``build_dir``.

    On the tree itself it waits forever on the instrumentation lock inside a callback.
    """
    try:
        with tempfile.TemporaryDirectory() as scratch:
            mirror = Path(scratch)
            skipped = {build_dir / ".cmake", store_dir.resolve()}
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
                raise CMakeToolError(
                    f"{' '.join(command)} did not finish within {timeout} s"
                ) from exc
            if completed.returncode != 0:
                detail = completed.stderr.strip() or f"exit code {completed.returncode}"
                raise CMakeToolError(f"{' '.join(command)} failed: {detail}")
            # ctest may print the resolved spelling; the longer one first, since it can contain
            # the shorter (/private/var/x holds /var/x).
            spellings = tuple(sorted({str(mirror.resolve()), str(mirror)}, key=len, reverse=True))
    except OSError as exc:
        raise CMakeToolError(f"cannot list a copy of the test files: {exc}") from exc
    try:
        document: object = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise CMakeToolError(f"{ctest} --show-only=json-v1 did not print JSON: {exc}") from exc
    return json.dumps(_replace_in_strings(document, spellings, str(build_dir)), indent=2) + "\n"
