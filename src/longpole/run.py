"""A run: the records of one pass, which :func:`longpole.facts.write_facts` puts into the report.

A run holds sessions (one per stored operation of the pass), the target graph,
one command per snippet, the test listing and the warnings raised while reading
the store (:mod:`longpole.records`). A session keeps the warnings capture stored
with its operation, apart from those. It lives in memory only, while
``report`` writes its facts into the report database.

Paths are :class:`~longpole.paths.RootedPath`, so a run says nothing about
where the build happened to live. The one exception is a command's trace file,
which lies in the store. Times are integer milliseconds since the
Unix epoch, as CMake writes them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from longpole.model import BuildHeader, HostLoad, ProcessMetrics, SystemInfo
from longpole.paths import PathRoots, RootedPath

SessionKind = Literal["configure", "build", "test", "install"]
EdgeKind = Literal["links", "orders", "compiles_with", "depends"]


@dataclass(frozen=True, kw_only=True)
class Frame:
    """One step of a CMake backtrace."""

    file: RootedPath
    line: int | None
    command: str | None


Backtrace = tuple[Frame, ...]
"""Where something was defined, innermost call first."""


@dataclass(frozen=True, kw_only=True)
class Session:
    """One stored operation of the run."""

    kind: SessionKind
    operation: str  # <key>/<kind>/<name> in the store
    start_ms: int  # earliest start among its commands
    duration_ms: int  # from that start to the latest end among its commands
    host: SystemInfo | None
    warnings: tuple[str, ...]
    labels: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Source:
    path: RootedPath
    generated: bool
    language: str | None  # as the File API spells it (``CXX``)


@dataclass(frozen=True, kw_only=True)
class Target:
    id: str  # File API target id
    name: str
    type: str
    # An ``IMPORTED`` target, not built here. An ``INTERFACE`` library is built
    # nowhere either, and says so by its type.
    imported: bool
    labels: tuple[str, ...]  # the ``LABELS`` property
    defined_at: Backtrace
    artifacts: tuple[RootedPath, ...]
    sources: tuple[Source, ...]


@dataclass(frozen=True, kw_only=True)
class TargetEdge:
    """A dependency between targets, with the CMake call that made it."""

    # ``links`` for ``target_link_libraries``, ``orders`` for ``add_dependencies``,
    # ``compiles_with`` for a compile-time dependency, ``depends`` for what the
    # generator makes the target wait for (CMake's ``dependencies``). On an interface
    # or imported target the first and third are its interface: what a consumer
    # inherits.
    kind: EdgeKind
    target: str  # the id of the dependent target
    dependency: str | None  # a target id, None when the dependency is not a target
    fragment: str | None  # the raw link fragment then, e.g. ``-lm``
    backtrace: Backtrace


@dataclass(frozen=True, kw_only=True)
class TargetGraph:
    nodes: tuple[Target, ...] = ()
    edges: tuple[TargetEdge, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Output:
    path: RootedPath
    size: int  # bytes


@dataclass(frozen=True, kw_only=True)
class Command:
    """One command CMake launched and timed: one instrumentation snippet."""

    id: str  # <session>:<n>, n counting the session's commands in start order
    session: SessionKind
    role: str
    # Exactly as CMake wrote it, None for the ``build`` role. CMake does not
    # shell-quote it (an argument is wrapped in ``"`` only when it has a space, and
    # inner quotes are not escaped), so this string is the fact and cannot always be
    # split back into words.
    command_line: str | None
    # A best-effort split of ``command_line``, for display. It can be wrong for
    # arguments with quotes or backslashes, so nothing may be derived from it.
    argv: tuple[str, ...] | None
    working_dir: RootedPath
    result: int | None  # exit code, None when CMake could not tell
    start_ms: int
    duration_ms: int
    outputs: tuple[Output, ...]
    # The name as the snippet gives it; :mod:`longpole.core.actions` matches it to a
    # File API id.
    target: str | None
    source: RootedPath | None
    language: str | None  # as the snippet spells it (``C++``)
    config: str | None
    test_name: str | None
    metrics: ProcessMetrics | None
    host_load: HostLoad | None
    extra: dict[str, object]  # snippet fields without a field of their own, verbatim
    # In the operation's folder. None also when the snippet's trace file is not there.
    trace: Path | None = None


@dataclass(frozen=True, kw_only=True)
class TestDefinition:
    """A test from ``ctest --show-only=json-v1``."""

    __test__ = False  # not a pytest class, whatever its name says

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
    """The records of one pass over a build tree."""

    header: BuildHeader
    # Every spelling of the source and build directories known when the records were
    # read, as written and resolved; plugins classify paths against them.
    roots: PathRoots
    sessions: tuple[Session, ...]  # in pipeline order
    targets: TargetGraph
    commands: tuple[Command, ...]
    tests: tuple[TestDefinition, ...]
    warnings: tuple[str, ...]
