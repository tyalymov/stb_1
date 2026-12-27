"""Value types the store and the run share.

The kind of an operation, the per-command metrics, the static host description
from an index, the two files the store keeps beside CMake's (the manifest of
an operation and the tree of a configure key), and the header that names the
build a run describes. The run has a module of its own.

Times are integer milliseconds, as CMake writes them. Fields that only newer
data versions carry are ``None`` when the data predates them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

STORE_FORMAT_VERSION: Final = 1
"""Version of the store layout described in ``docs/store-format.md``."""

OperationKind = Literal["configure", "build", "test", "install"]


@dataclass(frozen=True, kw_only=True)
class ProcessMetrics:
    """Kernel-reported resource usage of one step's child processes (data 1.2 and later)."""

    max_rss_kib: int
    user_time_us: int
    system_time_us: int


@dataclass(frozen=True, kw_only=True)
class HostLoad:
    """The whole machine around one step, not the step's own process.

    CMake records these when the query asks for ``dynamicSystemInformation``.
    """

    memory_used_before_kib: float
    memory_used_after_kib: float
    # One-minute averages. None when CMake wrote null: it does so when the average is
    # not above zero, as on an idle machine, or the platform cannot read it.
    load_average_before: float | None
    load_average_after: float | None


@dataclass(frozen=True, kw_only=True)
class SystemInfo:
    """Static description of the host, from an index's ``staticSystemInformation``."""

    os_name: str | None
    os_version: str | None
    hostname: str | None
    processor_name: str | None
    logical_cpus: int | None
    physical_cpus: int | None
    total_memory_mib: int | None


@dataclass(frozen=True, kw_only=True)
class Manifest:
    """What the callback knew when it stored an operation, as its ``manifest.json`` holds it."""

    format_version: int = STORE_FORMAT_VERSION
    # The hook whose index delivered the operation. A plain ``ninja`` run has no
    # hook of its own and arrives with the next one of any kind.
    hook: str
    labels: tuple[str, ...] = ()
    # The index's ``staticSystemInformation`` as CMake wrote it.
    host: dict[str, object] | None = None
    # What could not be stored while the rest of the operation is usable.
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Tree:
    """The build tree a configure key belongs to, as its ``tree.json`` holds it.

    Written by the first capture of the key, from the tree's ``CMakeCache.txt``.
    """

    # From the index, with symlinks resolved so two spellings of one directory
    # compare equal (``/var`` and ``/private/var`` on macOS).
    build_dir: str
    # ``CMAKE_HOME_DIRECTORY``, with symlinks resolved.
    source_dir: str | None
    cmake_version: str | None
    generator: str | None


@dataclass(frozen=True, kw_only=True)
class BuildHeader:
    # The build's operation name, such as ``2026-12-20_19-46-45.103``.
    build: str
    key: str
    tree: Tree | None
