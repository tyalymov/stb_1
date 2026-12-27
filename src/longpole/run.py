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
    file: RootedPath
    line: int | None
    command: str | None


Backtrace = tuple[Frame, ...]
"""Where something was defined, innermost call first."""


@dataclass(frozen=True, kw_only=True)
class Session:
    kind: SessionKind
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
    # An id too. None when the dependency is not a target.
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
    # Bytes.
    size: int


@dataclass(frozen=True, kw_only=True)
class Command:
    # <session>:<n>, n counting the session's commands in start order.
    id: str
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
    # The exit code. None when CMake could not tell.
    result: int | None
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
    # Snippet fields without a field of their own, verbatim.
    extra: dict[str, object]
    # In the operation's folder. None also when the snippet's trace file is not there.
    trace: Path | None = None


@dataclass(frozen=True, kw_only=True)
class TestDefinition:
    """A test from ``ctest --show-only=json-v1``."""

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
    header: BuildHeader
    # Every spelling of the source and build directories known when the records were
    # read, as written and resolved; plugins classify paths against them.
    roots: PathRoots
    # In pipeline order.
    sessions: tuple[Session, ...]
    targets: TargetGraph
    commands: tuple[Command, ...]
    tests: tuple[TestDefinition, ...]
    warnings: tuple[str, ...]
