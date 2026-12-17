"""A run: what ``longpole assemble`` makes out of the captures of one build tree.

A run is the unit every later stage reads. It holds sessions (one per kind of
capture), the target graph, one command per snippet, the test listing, files
that plugins attached, plugin output under ``ext`` and the warnings raised
while assembling. ``docs/run-format.md`` describes the file; the dataclasses
here mirror it field for field, and :func:`write_run` and :func:`read_run`
are the only code that touches ``run.json``.

Paths are :class:`~longpole.paths.RootedPath`, so a run says nothing about
where the build happened to live. Times are integer milliseconds since the
Unix epoch, as CMake writes them.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Final, Literal, cast, get_args

from longpole.errors import PluginError, RunFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import (
    DataVersion,
    Environment,
    HostLoad,
    PluginState,
    PluginStatus,
    ProcessMetrics,
)
from longpole.paths import Root, RootedPath

RUN_FORMAT_VERSION: Final = 1
"""Version of the ``run.json`` layout in ``docs/run-format.md``."""

RUN_FILE: Final = "run.json"
"""Name of the file inside ``runs/<id>/``."""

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
    """Identity of a run.

    Attributes:
        id: Run id, made like a capture id at assemble time.
        labels: Union of the labels of the selected captures.
        tool_version: longpole version that assembled the run.
        build_dir: The build tree, or ``None`` for a run without captures.
        source_dir: Top source dir of the project, or ``None`` without a configure capture.
        source_root: What ``source`` paths are relative to: the repo root if given, else
            ``source_dir``.
        source_spellings: Every spelling of the source root known at assemble:
            as written and resolved. Enrich matches paths against these and
            never asks the file system, so ids do not depend on it.
        build_spellings: The same for the build directory.
    """

    id: str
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
    """One capture of the run: configure, build, test or install.

    Attributes:
        kind: Which stage of the pipeline it records.
        capture: Id of the capture it came from.
        hook: CMake hook that produced the capture, e.g. ``postCMakeBuild``.
        data_version: Version of CMake's instrumentation data.
        start_ms: Earliest start among its commands.
        duration_ms: From that start to the latest end among its commands.
        environment: CMake version, generator, CPU count and ccache of the capture.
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
        id: ``<session>:<n>``, ``n`` being the position in the capture's index.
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
    """What the plugin that understands the captures hands over: the core of a run.

    Attributes:
        sessions: One per selected capture, in pipeline order.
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
    """The whole of ``run.json``.

    Attributes:
        format_version: :data:`RUN_FORMAT_VERSION`.
        run: Identity of the run.
        sessions: See :class:`RunRecords`.
        targets: See :class:`RunRecords`.
        commands: See :class:`RunRecords`.
        tests: See :class:`RunRecords`.
        attachments: Files plugins pointed at.
        ext: Plugin output, keyed by plugin id; each plugin writes only its own key.
        plugins: What each assemble plugin did.
        warnings: What assemble noticed and the report should show.
    """

    format_version: int = RUN_FORMAT_VERSION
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


def write_run(directory: Path, run: Run) -> None:
    """Write ``run.json`` into an existing directory."""
    text = json.dumps(asdict(run), indent=2, sort_keys=True) + "\n"
    (directory / RUN_FILE).write_text(text, encoding="utf-8")


def read_run(directory: Path) -> Run:
    """Read ``run.json`` from a run directory.

    Raises:
        FileNotFoundError: The directory has no ``run.json``.
        RunFormatError: The file is not JSON, has another format version, or
            has a missing field or a field of the wrong type.
    """
    path = directory / RUN_FILE
    try:
        fields = Fields(load_object(path))
        version = fields.integer("format_version")
        if version != RUN_FORMAT_VERSION:
            raise RunFormatError(
                f"{path}: format version {version}, this longpole reads {RUN_FORMAT_VERSION}"
            )
        return parse_run(fields)
    except FieldError as exc:
        raise RunFormatError(f"{path}: {exc}") from exc


def parse_run(fields: Fields) -> Run:
    """The run a document holds, ignoring keys it does not know.

    ``enriched.json`` carries a run's parts under the same keys and adds its
    own, so this reads both. It does not check the format version.

    Raises:
        FieldError: A field is missing or has the wrong type.
    """
    return Run(
        run=parse_header(fields.object("run")),
        sessions=tuple(_session(item) for item in fields.objects("sessions")),
        targets=_graph(fields.object("targets")),
        commands=tuple(_command(item) for item in fields.objects("commands")),
        tests=tuple(_test(item) for item in fields.objects("tests")),
        attachments=tuple(_attachment(item) for item in fields.objects("attachments")),
        ext=fields.optional_object("ext") or {},
        plugins=tuple(parse_plugin(item) for item in fields.objects("plugins")),
        warnings=fields.strings("warnings"),
    )


def parse_rooted(fields: Fields) -> RootedPath:
    """A rooted path from its ``root`` and ``path`` fields.

    Raises:
        FieldError: The root is not one of the known roots, or a field is missing.
    """
    root = fields.string("root")
    if root not in get_args(Root):
        raise FieldError(f"field 'root' must be one of {get_args(Root)}, got {root!r}")
    return RootedPath(root=cast(Root, root), path=fields.string("path"))


def parse_optional_rooted(fields: Fields, key: str) -> RootedPath | None:
    """A rooted path stored under ``key``, or ``None`` when the key is absent or null.

    Raises:
        FieldError: The object under ``key`` is not a rooted path.
    """
    nested = fields.optional_object(key)
    return None if nested is None else parse_rooted(Fields(nested))


def parse_backtrace(fields: Fields, key: str) -> Backtrace:
    """The frames stored under ``key``, innermost call first; an absent key is no frames.

    Raises:
        FieldError: A frame lacks its file or has a field of the wrong type.
    """
    return tuple(
        Frame(
            file=parse_rooted(item.object("file")),
            line=item.optional_int("line"),
            command=item.optional_string("command"),
        )
        for item in fields.objects(key)
    )


def parse_header(fields: Fields) -> RunHeader:
    """The ``run`` object: identity, labels and the three directories.

    Raises:
        FieldError: A required field is missing or has the wrong type.
    """
    return RunHeader(
        id=fields.string("id"),
        labels=fields.strings("labels"),
        tool_version=fields.string("tool_version"),
        build_dir=fields.optional_string("build_dir"),
        source_dir=fields.optional_string("source_dir"),
        source_root=fields.optional_string("source_root"),
        source_spellings=fields.strings("source_spellings"),
        build_spellings=fields.strings("build_spellings"),
    )


def parse_session_kind(fields: Fields, key: str) -> SessionKind:
    """A session kind stored under ``key``.

    Raises:
        FieldError: The value is not one of the session kinds.
    """
    kind = fields.string(key)
    if kind not in get_args(SessionKind):
        raise FieldError(f"field {key!r} must be one of {get_args(SessionKind)}, got {kind!r}")
    return cast(SessionKind, kind)


def _host(fields: Fields) -> Host:
    """A session's ``host`` object; every value may be ``null``.

    Raises:
        FieldError: A field has the wrong type.
    """
    return Host(
        os_name=fields.optional_string("os_name"),
        os_version=fields.optional_string("os_version"),
        hostname=fields.optional_string("hostname"),
        processor_name=fields.optional_string("processor_name"),
        logical_cpus=fields.optional_int("logical_cpus"),
        physical_cpus=fields.optional_int("physical_cpus"),
        total_memory_mib=fields.optional_int("total_memory_mib"),
        extra=fields.optional_object("extra") or {},
    )


def _environment(fields: Fields) -> Environment:
    """A session's ``environment`` object; ccache values are read as strings.

    Raises:
        FieldError: A field has the wrong type.
    """
    ccache = fields.optional_object("ccache")
    return Environment(
        cmake_version=fields.optional_string("cmake_version"),
        generator=fields.optional_string("generator"),
        cpu_count=fields.optional_int("cpu_count"),
        ccache={key: str(value) for key, value in ccache.items()} if ccache is not None else None,
    )


def _session(fields: Fields) -> Session:
    """One entry of ``sessions``.

    Raises:
        FieldError: A required field is missing or has the wrong type.
    """
    version = fields.object("data_version")
    host = fields.optional_object("host")
    return Session(
        kind=parse_session_kind(fields, "kind"),
        capture=fields.string("capture"),
        hook=fields.string("hook"),
        data_version=DataVersion(major=version.integer("major"), minor=version.integer("minor")),
        start_ms=fields.integer("start_ms"),
        duration_ms=fields.integer("duration_ms"),
        environment=_environment(fields.object("environment")),
        host=None if host is None else _host(Fields(host)),
    )


def _graph(fields: Fields) -> TargetGraph:
    """The ``targets`` object: nodes with their sources, then edges.

    Raises:
        FieldError: A required field is missing or has the wrong type.
    """
    nodes = tuple(
        Target(
            id=item.string("id"),
            name=item.string("name"),
            type=item.string("type"),
            imported=item.optional_bool("imported") or False,
            labels=item.strings("labels"),
            defined_at=parse_backtrace(item, "defined_at"),
            artifacts=tuple(parse_rooted(path) for path in item.objects("artifacts")),
            sources=tuple(
                Source(
                    path=parse_rooted(source.object("path")),
                    generated=source.optional_bool("generated") or False,
                    language=source.optional_string("language"),
                )
                for source in item.objects("sources")
            ),
        )
        for item in fields.objects("nodes")
    )
    edges = tuple(_edge(item) for item in fields.objects("edges"))
    return TargetGraph(nodes=nodes, edges=edges)


def _edge(fields: Fields) -> TargetEdge:
    """One entry of ``targets.edges``.

    Raises:
        FieldError: The kind is unknown, or a field has the wrong type.
    """
    kind = fields.string("kind")
    if kind not in get_args(EdgeKind):
        raise FieldError(f"field 'kind' must be one of {get_args(EdgeKind)}, got {kind!r}")
    return TargetEdge(
        kind=cast(EdgeKind, kind),
        target=fields.string("target"),
        dependency=fields.optional_string("dependency"),
        fragment=fields.optional_string("fragment"),
        backtrace=parse_backtrace(fields, "backtrace"),
    )


def _command(fields: Fields) -> Command:
    """One entry of ``commands``; ``extra`` is kept as it is.

    Raises:
        FieldError: A required field is missing or has the wrong type.
    """
    argv = fields.value("argv")
    metrics = fields.optional_object("metrics")
    load = fields.optional_object("host_load")
    return Command(
        id=fields.string("id"),
        session=parse_session_kind(fields, "session"),
        role=fields.string("role"),
        command_line=fields.optional_string("command_line"),
        argv=None if argv is None else fields.strings("argv"),
        working_dir=parse_rooted(fields.object("working_dir")),
        result=fields.optional_int("result"),
        start_ms=fields.integer("start_ms"),
        duration_ms=fields.integer("duration_ms"),
        outputs=tuple(
            Output(path=parse_rooted(item.object("path")), size=item.integer("size"))
            for item in fields.objects("outputs")
        ),
        target=fields.optional_string("target"),
        source=parse_optional_rooted(fields, "source"),
        language=fields.optional_string("language"),
        config=fields.optional_string("config"),
        test_name=fields.optional_string("test_name"),
        metrics=None if metrics is None else _metrics(Fields(metrics)),
        host_load=None if load is None else _host_load(Fields(load)),
        extra=fields.optional_object("extra") or {},
    )


def _metrics(fields: Fields) -> ProcessMetrics:
    """A command's ``metrics`` object.

    Raises:
        FieldError: A field is missing or is not an integer.
    """
    return ProcessMetrics(
        max_rss_kib=fields.integer("max_rss_kib"),
        user_time_us=fields.integer("user_time_us"),
        system_time_us=fields.integer("system_time_us"),
    )


def _host_load(fields: Fields) -> HostLoad:
    """A command's ``host_load`` object.

    Raises:
        FieldError: A field is missing or is not a number.
    """
    return HostLoad(
        memory_used_before_kib=fields.number("memory_used_before_kib"),
        memory_used_after_kib=fields.number("memory_used_after_kib"),
        load_average_before=fields.number("load_average_before"),
        load_average_after=fields.number("load_average_after"),
    )


def _test(fields: Fields) -> TestDefinition:
    """One entry of ``tests``.

    Raises:
        FieldError: A required field is missing or has the wrong type.
    """
    argv = fields.value("argv")
    return TestDefinition(
        name=fields.string("name"),
        config=fields.optional_string("config"),
        argv=None if argv is None else fields.strings("argv"),
        program=parse_optional_rooted(fields, "program"),
        working_dir=parse_optional_rooted(fields, "working_dir"),
        defined_at=parse_backtrace(fields, "defined_at"),
        properties=fields.optional_object("properties") or {},
    )


def _attachment(fields: Fields) -> Attachment:
    """One entry of ``attachments``.

    Raises:
        FieldError: A required field is missing or has the wrong type.
    """
    return Attachment(
        id=fields.string("id"),
        kind=fields.string("kind"),
        plugin=fields.string("plugin"),
        path=fields.string("path"),
        command=fields.optional_string("command"),
    )


def parse_plugin(fields: Fields) -> PluginStatus:
    """One entry of ``plugins``.

    Raises:
        FieldError: The status is unknown, or a field has the wrong type.
    """
    status = fields.string("status")
    if status not in get_args(PluginState):
        raise FieldError(f"field 'status' must be one of {get_args(PluginState)}, got {status!r}")
    return PluginStatus(
        id=fields.string("id"),
        version=fields.string("version"),
        status=cast(PluginState, status),
        elapsed_ms=fields.integer("elapsed_ms"),
        message=fields.optional_string("message"),
        warnings=fields.strings("warnings"),
    )
