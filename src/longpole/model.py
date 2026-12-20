"""Value types the capture dump and the run share.

The CMake data version, the per-command metrics, the static host description
from an index, the environment of a capture, the plugin statuses of the
stages and the manifest that says where, when and how a capture was taken.
The run, the enriched graph and the report have modules of their own.

Times are integer milliseconds, as CMake writes them. Fields that only newer
data versions carry are ``None`` when the data predates them.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Literal

DUMP_FORMAT_VERSION: Final = 5
"""Version of the on-disk capture layout described in ``docs/dump-format.md``."""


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
    """Everything about the machine and checkout that is not in CMake's data.

    Attributes:
        cmake_version: Version of the CMake that configured the tree, from its cache.
        generator: CMake generator of the build tree, e.g. ``Ninja``.
        cpu_count: Logical CPUs visible to longpole when it captured the capture.
        ccache: ``ccache`` statistics as key/value text, or ``None`` without ccache.
    """

    cmake_version: str | None
    generator: str | None
    cpu_count: int | None
    ccache: dict[str, str] | None = None


def new_capture_id(now: datetime) -> str:
    """Make a capture id that sorts by capture time: ``20261031T140557.123Z-5d3136``.

    The id is the UTC capture time to the millisecond, then six random hex
    digits. Milliseconds matter: a build and the ctest run right after it are
    often captured within the same second, and the name alone has to order them.
    """
    stamp = now.strftime("%Y%m%dT%H%M%S") + f".{now.microsecond // 1000:03d}Z"
    return f"{stamp}-{secrets.token_hex(3)}"


def capture_time(capture_id: str) -> datetime:
    """Read the capture time back from an id made by :func:`new_capture_id`."""
    return datetime.strptime(capture_id[:19], "%Y%m%dT%H%M%S.%f").replace(tzinfo=UTC)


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
    """What the callback knew at capture time, as ``manifest.json`` holds it.

    Attributes:
        format_version: Dump layout version, :data:`DUMP_FORMAT_VERSION`.
        tool_version: longpole version that wrote the dump.
        hook: Hook that produced the index: ``postCMakeBuild``, ``postCTest``,
            ``manual`` and so on.
        build_dir: Build tree the data came from, with symlinks resolved so
            two spellings of one directory compare equal (``/var`` and
            ``/private/var`` on macOS).
        environment: Machine and checkout state.
        labels: Free-form tags the caller passed, e.g. ``sha:<commit>``.
        warnings: What could not be stored, such as a missing trace file or the
            test listing, while the rest of the capture is usable.
    """

    format_version: int = DUMP_FORMAT_VERSION
    tool_version: str
    hook: str
    build_dir: str
    environment: Environment
    labels: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
