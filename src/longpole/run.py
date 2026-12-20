"""A run: the records of one pass over a build tree, as plugins read them.

A run holds sessions (one per stored operation of the pass), the target graph,
one command per snippet, the test listing, files that plugins attached, plugin
output under ``ext`` and the warnings raised while reading the store. It lives
in memory only, for one ``analyze``; ``docs/graph.md`` describes what plugins
see of it.

Paths are :class:`~longpole.paths.RootedPath`, so a run says nothing about
where the build happened to live. Times are integer milliseconds since the
Unix epoch, as CMake writes them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final, Literal

from longpole.errors import PluginError
from longpole.model import DataVersion, Environment, HostLoad, PluginStatus, ProcessMetrics
from longpole.paths import RootedPath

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
class RunHeader:
    """Where a run's paths are rooted, and its labels.

    Attributes:
        labels: Union of the labels of the operations of the pass.
        tool_version: longpole version that assembled the run.
        build_dir: The build tree, or ``None`` for a run without a build.
        source_dir: Top source dir of the project, or ``None`` without a configure.
        source_root: What ``source`` paths are relative to: the repo root if given, else
            ``source_dir``.
        source_spellings: Every spelling of the source root known at assemble:
            as written and resolved. Enrich matches paths against these and
            never asks the file system, so ids do not depend on it.
        build_spellings: The same for the build directory.
    """

    labels: tuple[str, ...]
    tool_version: str
    build_dir: str | None
    source_dir: str | None
    source_root: str | None
    source_spellings: tuple[str, ...] = ()
    build_spellings: tuple[str, ...] = ()

    def absolute(self, path: RootedPath) -> str:
        """The path as a person reads it: joined to its root, when the run knows the root.

        A path whose root is unknown stays as stored, relative to that root.
        """
        base = {"source": self.source_root, "build": self.build_dir}.get(path.root)
        if base is None or path.path == ".":
            return base or path.path
        return f"{base.rstrip('/')}/{path.path}"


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
class Attachment:
    """A file a plugin points at.

    Attributes:
        id: ``<plugin>/<n>``.
        kind: What the file is, e.g. ``cmake-compile-trace``.
        plugin: Id of the plugin that attached it.
        path: Path relative to the store root; the file is not copied.
        command: Id of the command it belongs to, if any.
    """

    id: str
    kind: str
    plugin: str
    path: str
    command: str | None


@dataclass(frozen=True, kw_only=True)
class RunRecords:
    """What the plugin that understands CMake's files hands over: the core of a run.

    Attributes:
        sessions: One per operation of the pass, in pipeline order.
        targets: The target graph.
        commands: One per snippet.
        tests: The test listing.
    """

    sessions: tuple[Session, ...] = ()
    targets: TargetGraph = field(default_factory=TargetGraph)
    commands: tuple[Command, ...] = ()
    tests: tuple[TestDefinition, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Run:
    """The records of one pass and what the assemble plugins added to them.

    Attributes:
        run: Roots and labels of the run.
        sessions: See :class:`RunRecords`.
        targets: See :class:`RunRecords`.
        commands: See :class:`RunRecords`.
        tests: See :class:`RunRecords`.
        attachments: Files plugins pointed at.
        ext: Plugin output, keyed by plugin id; each plugin writes only its own key.
        plugins: What each assemble plugin did.
        warnings: What assemble noticed and the report should show.
    """

    run: RunHeader
    sessions: tuple[Session, ...]
    targets: TargetGraph
    commands: tuple[Command, ...]
    tests: tuple[TestDefinition, ...]
    attachments: tuple[Attachment, ...]
    ext: dict[str, object]
    plugins: tuple[PluginStatus, ...]
    warnings: tuple[str, ...]


class RunDraft:
    """What the assemble plugins have written so far; :meth:`finish` makes the run of it.

    Each plugin reaches it through its context, which fixes whose ``ext`` and
    attachments it writes. Parts are kept per plugin, so that a plugin that
    failed can be dropped whole: a run never holds half of a plugin's output.
    """

    def __init__(self) -> None:
        """Start with nothing written."""
        self._records_owner: str | None = None
        self._records: RunRecords | None = None
        self._ext: dict[str, dict[str, object]] = {}
        self._attachments: dict[str, list[Attachment]] = {}

    def records(self) -> RunRecords | None:
        """The records a plugin handed over, or ``None`` before that."""
        return self._records

    def set_records(self, plugin_id: str, records: RunRecords) -> None:
        """Take the records of the run; only one plugin may give them, once.

        Raises:
            PluginError: Records were already set, by this or another plugin.
        """
        if self._records_owner is not None:
            raise PluginError(
                f"plugin {plugin_id} set the records of the run, "
                f"but {self._records_owner} already did"
            )
        self._records_owner = plugin_id
        self._records = records

    def set_ext(self, plugin_id: str, data: dict[str, object]) -> None:
        """Replace the plugin's ``ext`` entry."""
        self._ext[plugin_id] = data

    def attach(self, plugin_id: str, *, kind: str, path: str, command: str | None) -> Attachment:
        """Add an attachment of the plugin and give it the id ``<plugin>/<n>``."""
        mine = self._attachments.setdefault(plugin_id, [])
        attachment = Attachment(
            id=f"{plugin_id}/{len(mine)}", kind=kind, plugin=plugin_id, path=path, command=command
        )
        mine.append(attachment)
        return attachment

    def finish(
        self, header: RunHeader, statuses: tuple[PluginStatus, ...], warnings: tuple[str, ...]
    ) -> Run:
        """Build the run, leaving out what plugins that did not end ``ok`` wrote.

        An attachment that points at a command the kept records do not have
        goes with them.
        """
        failed = {status.id for status in statuses if status.status != "ok"}
        records = self._records if self._records_owner not in failed else None
        records = records or RunRecords()
        known = {command.id for command in records.commands}
        attachments = tuple(
            attachment
            for plugin_id, mine in self._attachments.items()
            if plugin_id not in failed
            for attachment in mine
            if attachment.command is None or attachment.command in known
        )
        return Run(
            run=header,
            sessions=records.sessions,
            targets=records.targets,
            commands=records.commands,
            tests=records.tests,
            attachments=attachments,
            ext={pid: data for pid, data in self._ext.items() if pid not in failed},
            plugins=statuses,
            warnings=warnings,
        )
