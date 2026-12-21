"""A run: the records of one pass over a build tree, as plugins read them.

A run holds sessions (one per stored operation of the pass), the target graph,
one command per snippet, the test listing and the warnings raised while reading
the store (:mod:`longpole.records`). It lives in memory only, for one
``analyze``; ``docs/graph.md`` describes what plugins see of it.

Paths are :class:`~longpole.paths.RootedPath`, so a run says nothing about
where the build happened to live. The one exception is a command's trace file,
which lies in the store. Times are integer milliseconds since the
Unix epoch, as CMake writes them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from longpole.model import BuildHeader, DataVersion, Environment, HostLoad, ProcessMetrics
from longpole.paths import PathRoots, RootedPath

WRAPPER_ROLES: Final = frozenset({"build", "cmakeBuild", "cmakeInstall", "ctest"})
"""Roles of commands that time a whole invocation and enclose the other commands.

They count as commands but are left out of phase totals and busy time, since
adding them to the commands they contain would count that time twice.
"""

SessionKind = Literal["configure", "build", "test", "install"]
EdgeKind = Literal["links", "orders", "compiles_with", "depends"]


@dataclass(frozen=True, kw_only=True)
class Frame:
    """One step of a CMake backtrace.

    Attributes:
        file: The ``CMakeLists.txt`` or ``.cmake`` file.
        line: Line in that file, if CMake gave one.
        command: The CMake command called there, if CMake gave one.
    """

    file: RootedPath
    line: int | None
    command: str | None


Backtrace = tuple[Frame, ...]
"""Where something was defined, innermost call first."""


@dataclass(frozen=True, kw_only=True)
class Host:
    """The static description of the machine, from an instrumentation index.

    Attributes:
        os_name: Operating system name.
        os_version: Operating system version.
        hostname: Host name.
        processor_name: CPU model name.
        logical_cpus: Logical CPU count.
        physical_cpus: Physical CPU count.
        total_memory_mib: Installed memory in MiB.
        extra: Index fields without a field of their own, verbatim.
    """

    os_name: str | None
    os_version: str | None
    hostname: str | None
    processor_name: str | None
    logical_cpus: int | None
    physical_cpus: int | None
    total_memory_mib: int | None
    extra: dict[str, object]


@dataclass(frozen=True, kw_only=True)
class Session:
    """One stored operation of the run: configure, build, test or install.

    Attributes:
        kind: Which stage of the pipeline it records.
        capture: Id of the operation it came from, ``<key>/<kind>/<name>``.
        hook: CMake hook whose index delivered the operation, e.g. ``postCMakeBuild``.
        data_version: Version of CMake's instrumentation data.
        start_ms: Earliest start among its commands.
        duration_ms: From that start to the latest end among its commands.
        environment: CMake version and generator of the tree.
        host: The machine, when the index described it.
    """

    kind: SessionKind
    capture: str
    hook: str
    data_version: DataVersion
    start_ms: int
    duration_ms: int
    environment: Environment
    host: Host | None


@dataclass(frozen=True, kw_only=True)
class Source:
    """A source file of a target.

    Attributes:
        path: The file.
        generated: Whether the build generates it.
        language: Language in the File API spelling (``CXX``), or ``None``.
    """

    path: RootedPath
    generated: bool
    language: str | None


@dataclass(frozen=True, kw_only=True)
class Target:
    """One CMake target.

    Attributes:
        id: File API target id, unique within the build tree.
        name: Target name as written in ``CMakeLists.txt``.
        type: ``EXECUTABLE``, ``SHARED_LIBRARY``, ``INTERFACE_LIBRARY`` and so on.
        imported: Not built here: an ``IMPORTED`` target. An ``INTERFACE`` library
            is built nowhere either, and says so by its type.
        labels: The ``LABELS`` property.
        defined_at: The ``add_library`` or ``add_executable`` call.
        artifacts: Files the target produces.
        sources: Source files of the target.
    """

    id: str
    name: str
    type: str
    imported: bool
    labels: tuple[str, ...]
    defined_at: Backtrace
    artifacts: tuple[RootedPath, ...]
    sources: tuple[Source, ...]


@dataclass(frozen=True, kw_only=True)
class TargetEdge:
    """A dependency between targets, with the CMake call that made it.

    Attributes:
        kind: ``links`` for ``target_link_libraries``, ``orders`` for ``add_dependencies``,
            ``compiles_with`` for a compile-time dependency, ``depends`` for what the
            generator makes the target wait for (CMake's ``dependencies``). On an
            interface or imported target the first and third are its interface:
            what a consumer inherits.
        target: Id of the dependent target.
        dependency: Id of the target it depends on; ``None`` when the dependency is not a target.
        fragment: The raw link fragment when it is not a target, e.g. ``-lm``.
        backtrace: The call that declared the dependency.
    """

    kind: EdgeKind
    target: str
    dependency: str | None
    fragment: str | None
    backtrace: Backtrace


@dataclass(frozen=True, kw_only=True)
class TargetGraph:
    """The targets of the build tree and what depends on what.

    Attributes:
        nodes: Every target.
        edges: Every dependency.
    """

    nodes: tuple[Target, ...] = ()
    edges: tuple[TargetEdge, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Output:
    """A file a command produced.

    Attributes:
        path: The file.
        size: Size in bytes.
    """

    path: RootedPath
    size: int


@dataclass(frozen=True, kw_only=True)
class Command:
    """One command CMake launched and timed: one instrumentation snippet.

    Attributes:
        id: ``<session>:<n>``, ``n`` counting the session's commands in start order.
        session: Kind of the session it belongs to.
        role: What kind of command it was, as the snippet says.
        command_line: The command line exactly as CMake wrote it; ``None`` for the
            ``build`` role. CMake does not shell-quote it (an argument is wrapped in
            ``"`` only when it has a space, and inner quotes are not escaped), so
            this string is the fact and cannot always be split back into words.
        argv: A best-effort split of ``command_line`` into words, for display; ``None``
            when there is no command line. It can be wrong for arguments with quotes
            or backslashes, so nothing may be derived from it.
        working_dir: Directory it ran in.
        result: Exit code, or ``None`` when CMake could not tell.
        start_ms: Start, milliseconds since the epoch.
        duration_ms: Wall-clock duration.
        outputs: Files it produced.
        target: Target name as the snippet gives it; a later stage matches it to a
            File API id.
        source: Source file of a compile.
        language: Language as the snippet spells it (``C++``).
        config: Build configuration, ``None`` when empty or not carried.
        test_name: Name of the test for a ``test`` command.
        metrics: Resource usage of the command (data 1.2 and later).
        host_load: Host memory and load around the command, when requested.
        extra: Snippet fields without a field of their own, verbatim.
        trace: The compile trace CMake stored for it in the operation's folder,
            ``None`` when it has none or the file is not there.
    """

    id: str
    session: SessionKind
    role: str
    command_line: str | None
    argv: tuple[str, ...] | None
    working_dir: RootedPath
    result: int | None
    start_ms: int
    duration_ms: int
    outputs: tuple[Output, ...]
    target: str | None
    source: RootedPath | None
    language: str | None
    config: str | None
    test_name: str | None
    metrics: ProcessMetrics | None
    host_load: HostLoad | None
    extra: dict[str, object]
    trace: Path | None = None


@dataclass(frozen=True, kw_only=True)
class TestDefinition:
    """A test from ``ctest --show-only=json-v1``.

    Attributes:
        name: Test name.
        config: Configuration the test is defined for, if any.
        argv: The test command.
        program: ``argv[0]`` when it is an absolute path, so a test can be matched to an artifact.
        working_dir: From the ``WORKING_DIRECTORY`` property.
        defined_at: The ``add_test`` call.
        properties: Every test property, raw.
    """

    __test__ = False  # not a pytest class, whatever its name says

    name: str
    config: str | None
    argv: tuple[str, ...] | None
    program: RootedPath | None
    working_dir: RootedPath | None
    defined_at: Backtrace
    properties: dict[str, object]


@dataclass(frozen=True, kw_only=True)
class Run:
    """The records of one pass over a build tree.

    Attributes:
        header: Which build the run is about, and where its paths are rooted.
        roots: Every spelling of the source root and the build directory known
            when the records were read, as written and resolved; plugins
            classify paths against them.
        sessions: One per operation of the pass, in pipeline order.
        targets: The target graph.
        commands: One per snippet.
        tests: The test listing.
        warnings: What reading the records noticed and the report should show.
    """

    header: BuildHeader
    roots: PathRoots
    sessions: tuple[Session, ...]
    targets: TargetGraph
    commands: tuple[Command, ...]
    tests: tuple[TestDefinition, ...]
    warnings: tuple[str, ...]
