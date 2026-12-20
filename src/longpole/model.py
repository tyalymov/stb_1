"""Value types the store and the run share.

The CMake data version, the per-command metrics, the static host description
from an index, the environment of a session, the plugin statuses of the
stages, the two files the store keeps beside CMake's (the manifest of an
operation and the tree of a configure key), and the header that names the build
a run and its report describe. The run, the enriched graph and the report have
modules of their own.

Times are integer milliseconds, as CMake writes them. Fields that only newer
data versions carry are ``None`` when the data predates them.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal

from longpole.paths import RootedPath

STORE_FORMAT_VERSION: Final = 5
"""Version of the store layout described in ``docs/store-format.md``."""


@dataclass(frozen=True, kw_only=True)
class DataVersion:
    """Version of CMake's instrumentation data, ``major.minor``.

    Attributes:
        major: Always 1 for the v1 API.
        minor: 0 for CMake 4.3, 1 for 4.4, 2 for 4.5.
    """

    major: int
    minor: int

    def __str__(self) -> str:
        """Format the version the way CMake prints it."""
        return f"{self.major}.{self.minor}"


@dataclass(frozen=True, kw_only=True)
class ProcessMetrics:
    """Kernel-reported resource usage of one step's child processes (data 1.2 and later).

    Attributes:
        max_rss_kib: Peak resident set size in KiB.
        user_time_us: CPU time spent in user mode, microseconds.
        system_time_us: CPU time spent in the kernel, microseconds.
    """

    max_rss_kib: int
    user_time_us: int
    system_time_us: int

    @property
    def cpu_time_us(self) -> int:
        """User plus system time, the noise-resistant cost of a step."""
        return self.user_time_us + self.system_time_us


@dataclass(frozen=True, kw_only=True)
class HostLoad:
    """Host-wide memory and load average sampled around one step.

    CMake records these when the query asks for ``dynamicSystemInformation``.
    They describe the whole machine, not the step's own process.

    Attributes:
        memory_used_before_kib: Host memory in use when the step started.
        memory_used_after_kib: Host memory in use when the step finished.
        load_average_before: One-minute load average at start.
        load_average_after: One-minute load average at finish.
    """

    memory_used_before_kib: float
    memory_used_after_kib: float
    load_average_before: float
    load_average_after: float


@dataclass(frozen=True, kw_only=True)
class SystemInfo:
    """Static description of the host, from an index's ``staticSystemInformation``.

    CMake fills these from ``cmake_host_system_information()``; any of them
    may be ``None`` when the platform does not report it. ``raw`` keeps the
    complete object so nothing is lost to the typed subset.

    Attributes:
        os_name: Operating system name, e.g. ``macOS`` or ``Linux``.
        os_version: Operating system version or build id.
        hostname: Host name.
        processor_name: Processor model string.
        logical_cpus: Number of logical cores.
        physical_cpus: Number of physical cores.
        total_memory_mib: Total physical memory in MiB.
        raw: The whole ``staticSystemInformation`` object as CMake wrote it.
    """

    os_name: str | None
    os_version: str | None
    hostname: str | None
    processor_name: str | None
    logical_cpus: int | None
    physical_cpus: int | None
    total_memory_mib: int | None
    raw: dict[str, object] = field(default_factory=dict[str, object])


@dataclass(frozen=True, kw_only=True)
class Environment:
    """The tree's CMake and generator, from its ``tree.json``; not in CMake's data.

    Attributes:
        cmake_version: Version of the CMake that configured the tree.
        generator: CMake generator of the build tree, e.g. ``Ninja``.
    """

    cmake_version: str | None
    generator: str | None


def new_capture_id(now: datetime) -> str:
    """Make a run id that sorts by time: ``20261031T140557.123Z-5d3136``.

    The id is the UTC time to the millisecond, then six random hex digits.
    Milliseconds matter: two runs assembled within one second are still ordered
    by their names.
    """
    stamp = now.strftime("%Y%m%dT%H%M%S") + f".{now.microsecond // 1000:03d}Z"
    return f"{stamp}-{secrets.token_hex(3)}"


PluginState = Literal["ok", "failed", "skipped"]


@dataclass(frozen=True, kw_only=True)
class PluginStatus:
    """What one plugin did in a stage, as the file the stage writes records it.

    Attributes:
        id: Plugin id, e.g. ``core.cmake``.
        version: Plugin version that ran.
        status: ``ok``, ``failed`` or ``skipped``.
        elapsed_ms: Wall time the plugin took.
        message: Why it failed or was skipped.
        warnings: Things the plugin could not do that leave its part usable.
    """

    id: str
    version: str
    status: PluginState
    elapsed_ms: int
    message: str | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Manifest:
    """What the callback knew when it stored an operation, as its ``manifest.json`` holds it.

    Attributes:
        format_version: Store layout version, :data:`STORE_FORMAT_VERSION`.
        tool_version: longpole version that stored the operation.
        hook: Hook whose index delivered the operation: ``postCMakeBuild``,
            ``postCTest`` and so on. A plain ``ninja`` run has no hook of its own
            and arrives with the next one of any kind.
        labels: Free-form tags the caller passed, e.g. ``sha:<commit>``.
        host: The index's ``staticSystemInformation`` as CMake wrote it, or
            ``None`` when the query did not ask for it.
        warnings: What could not be stored, such as a missing trace file or the
            test listing, while the rest of the operation is usable.
    """

    format_version: int = STORE_FORMAT_VERSION
    tool_version: str
    hook: str
    labels: tuple[str, ...] = ()
    host: dict[str, object] | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Tree:
    """The build tree a configure key belongs to, as its ``tree.json`` holds it.

    Written by the first capture of the key, from the tree's ``CMakeCache.txt``.

    Attributes:
        build_dir: Build tree from the index, with symlinks resolved so two
            spellings of one directory compare equal (``/var`` and
            ``/private/var`` on macOS).
        cmake_version: Version of the CMake that configured the tree.
        generator: CMake generator of the tree, e.g. ``Ninja``.
    """

    build_dir: str
    cmake_version: str | None
    generator: str | None


@dataclass(frozen=True, kw_only=True)
class BuildHeader:
    """Which build a report describes, and where its paths are rooted.

    Attributes:
        build: The build's operation name, such as ``2026-12-20_19-46-45.103``, or
            ``None`` when the store had no build.
        key: The configure key the build lies under, or ``None`` without a build.
        tree: The key's build tree, CMake version and generator, or ``None`` when
            unknown.
        source_dir: Top source directory of the project, or ``None`` without a configure.
        source_root: What ``source`` paths are relative to: the repo root if given,
            else ``source_dir``.
        labels: The labels of the operations the run was made of.
        tool_version: longpole version that made the report.
    """

    build: str | None
    key: str | None
    tree: Tree | None
    source_dir: str | None
    source_root: str | None
    labels: tuple[str, ...]
    tool_version: str

    @property
    def build_dir(self) -> str | None:
        """The build tree, or ``None`` when unknown."""
        return self.tree.build_dir if self.tree is not None else None

    def absolute(self, path: RootedPath) -> str:
        """The path as a person reads it: joined to its root, when the header knows the root.

        A path whose root is unknown stays as stored, relative to that root.
        """
        base = {"source": self.source_root, "build": self.build_dir}.get(path.root)
        if base is None or path.path == ".":
            return base or path.path
        return f"{base.rstrip('/')}/{path.path}"
