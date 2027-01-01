"""Paths are RootedPath; a command's trace file is a path in the store."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from longpole.paths import PathRoots, RootedPath
from longpole.store import OperationKind, Tree

EdgeKind = Literal["links", "orders", "compiles_with", "depends"]


@dataclass(frozen=True, kw_only=True)
class Frame:
    file: RootedPath
    line: int | None
    command: str | None


Backtrace = tuple[Frame, ...]


@dataclass(frozen=True, kw_only=True)
class SystemInfo:
    os_name: str | None
    os_version: str | None
    hostname: str | None
    processor_name: str | None
    logical_cpus: int | None
    physical_cpus: int | None
    total_memory_mib: int | None


@dataclass(frozen=True, kw_only=True)
class Session:
    kind: OperationKind
    # <key>/<kind>/<name> in the store.
    operation: str
    # The earliest start among its commands.
    start_ms: int
    # From that start to the latest end among its commands.
    duration_ms: int
    host: SystemInfo | None
    warnings: tuple[str, ...]
    labels: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Source:
    path: RootedPath
    generated: bool
    # As the File API spells it (``CXX``).
    language: str | None


@dataclass(frozen=True, kw_only=True)
class Target:
    # The File API target id.
    id: str
    name: str
    type: str
    # An ``IMPORTED`` target, not built here. An ``INTERFACE`` library is built
    # nowhere either, and says so by its type.
    imported: bool
    labels: tuple[str, ...]
    defined_at: Backtrace
    artifacts: tuple[RootedPath, ...]
    sources: tuple[Source, ...]


@dataclass(frozen=True, kw_only=True)
class TargetEdge:
    # ``links`` for ``target_link_libraries``, ``orders`` for ``add_dependencies``,
    # ``compiles_with`` for a compile-time dependency, ``depends`` for what the
    # generator makes the target wait for (CMake's ``dependencies``). On an interface
    # or imported target the first and third are its interface: what a consumer
    # inherits.
    kind: EdgeKind
    # The id of the dependent target.
    target: str
    # None when the dependency is not a target.
    dependency: str | None
    # The raw link fragment then, e.g. ``-lm``.
    fragment: str | None
    backtrace: Backtrace


@dataclass(frozen=True, kw_only=True)
class TargetGraph:
    nodes: tuple[Target, ...] = ()
    edges: tuple[TargetEdge, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Output:
    path: RootedPath
    size: int


@dataclass(frozen=True, kw_only=True)
class ProcessMetrics:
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
class Command:
    # <session>:<n>, n counting the session's commands in start order.
    id: str
    session: OperationKind
    role: str
    # Exactly as CMake wrote it, None for the ``build`` role. CMake does not
    # shell-quote it (an argument is wrapped in ``"`` only when it has a space, and
    # inner quotes are not escaped), so this string is the fact and cannot always be
    # split back into words.
    command_line: str | None
    working_dir: RootedPath
    # None when CMake could not tell.
    result: int | None
    stdout: str | None
    stderr: str | None
    start_ms: int
    duration_ms: int
    outputs: tuple[Output, ...]
    # The name as the snippet gives it; :mod:`longpole.core.actions` matches it to a
    # File API id.
    target: str | None
    source: RootedPath | None
    # As the snippet spells it (``C++``).
    language: str | None
    config: str | None
    test_name: str | None
    metrics: ProcessMetrics | None
    host_load: HostLoad | None
    # Snippet fields longpole does not know, verbatim.
    extra: dict[str, object]
    # In the operation's folder. None also when the snippet's trace file is not there.
    trace: Path | None = None


@dataclass(frozen=True, kw_only=True)
class TestDefinition:
    # Not a pytest class, whatever its name says.
    __test__ = False

    name: str
    config: str | None
    argv: tuple[str, ...] | None
    # ``argv[0]`` when it is an absolute path, so a test can be matched to an artifact.
    program: RootedPath | None
    working_dir: RootedPath | None
    defined_at: Backtrace
    properties: dict[str, object]


@dataclass(frozen=True, kw_only=True)
class Run:
    # The build's operation name, such as ``2026-12-20_19-46-45.103``.
    build: str
    key: str
    tree: Tree | None
    roots: PathRoots
    # In pipeline order.
    sessions: tuple[Session, ...]
    targets: TargetGraph
    commands: tuple[Command, ...]
    tests: tuple[TestDefinition, ...]
    # Of the read; what capture warned about is on its session.
    warnings: tuple[str, ...]
