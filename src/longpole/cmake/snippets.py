"""Read CMake's instrumentation index and snippet files.

CMake hands a callback the path of an index file. The index names the build
tree, the hook that fired and the snippet files written since the previous
index, all relative to its data directory. Once every callback has returned,
CMake deletes the index and the snippets, so whoever reads them has to do it
right then or work from a copy.

:func:`read_index` reads the index and validates it against the vendored
schema. :func:`command_from_snippet` turns one snippet into a run command, and
:func:`read_show_only` answers the one question the store asks of a snippet
without parsing it whole.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from longpole.cmake.schema import validate
from longpole.errors import IndexFormatError, SnippetFormatError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import DataVersion, HostLoad, ProcessMetrics, SystemInfo
from longpole.paths import PathRoots
from longpole.run import Command, Output, SessionKind

MAPPED_FIELDS = frozenset(
    {
        "role",
        "command",
        "workingDir",
        "result",
        "timeStart",
        "duration",
        "target",
        "outputs",
        "outputSizes",
        "source",
        "language",
        "config",
        "testName",
        "processMetrics",
        "dynamicSystemInformation",
    }
)
"""Snippet fields that become a field of :class:`~longpole.run.Command`.

``version`` is neither mapped nor kept: the session records the data version.
Every other snippet field goes to ``Command.extra``. ``cmakeContent`` and
``traceFile`` must stay there: ``core.cmake`` reads them from ``extra`` to
attach the files they name.
"""


@dataclass(frozen=True, kw_only=True)
class Index:
    """One parsed index file.

    Attributes:
        path: Where the index was read from.
        version: Data version of the index and its snippets.
        build_dir: Build tree the data belongs to, as CMake wrote it.
        data_dir: Directory the snippet paths are relative to. Usually the
            ``dataDir`` CMake wrote; a relocated copy may say otherwise.
        hook: Hook that triggered the indexing, or ``manual``.
        snippet_paths: Absolute paths of the listed snippets, in index order.
        system: Static host information, when the query asked for it.
        trace_path: Google Trace Event file CMake wrote, when the query asked
            for the ``trace`` option.
    """

    path: Path
    version: DataVersion
    build_dir: Path
    data_dir: Path
    hook: str
    snippet_paths: tuple[Path, ...]
    system: SystemInfo | None
    trace_path: Path | None


def read_index(path: Path, *, data_dir: Path | None = None, validate_schema: bool = True) -> Index:
    """Read an index file.

    Nothing on disk is modified. The returned snippet paths are not checked
    for existence.

    Raises:
        FileNotFoundError: ``path`` does not exist. CMake deletes the index
            once callbacks finish, so a late read is a real failure.
        IndexFormatError: The file is not a JSON object or a field has the
            wrong type.
        SchemaError: ``validate_schema`` is on and the document violates the
            index schema.
    """
    try:
        document = load_object(path)
        if validate_schema:
            validate("index", document, source=str(path))
        fields = Fields(document)
        recorded_data_dir = Path(fields.string("dataDir"))
        resolved_data_dir = data_dir if data_dir is not None else recorded_data_dir
        static = fields.optional_object("staticSystemInformation")
        trace = fields.optional_string("trace")
        return Index(
            path=path,
            version=_data_version(fields),
            build_dir=Path(fields.string("buildDir")),
            data_dir=resolved_data_dir,
            hook=fields.string("hook"),
            snippet_paths=tuple(resolved_data_dir / name for name in fields.strings("snippets")),
            system=system_info_from_static(static) if static is not None else None,
            trace_path=resolved_data_dir / trace if trace is not None else None,
        )
    except FieldError as exc:
        raise IndexFormatError(f"index file {path}: {exc}") from exc


def read_show_only(path: Path) -> bool:
    """Whether a snippet is a ``ctest -N`` listing, which runs no test.

    Raises:
        FileNotFoundError: ``path`` does not exist.
        SnippetFormatError: The file is not a JSON object or ``showOnly`` is
            not a boolean.
    """
    try:
        return Fields(load_object(path)).optional_bool("showOnly") is True
    except FieldError as exc:
        raise SnippetFormatError(f"snippet file {path}: {exc}") from exc


def command_from_snippet(
    snippet: Json, *, id: str, session: SessionKind, roots: PathRoots
) -> tuple[Command, tuple[str, ...]]:
    """Turn one parsed snippet into a run command, with the warnings it raised.

    Pure: no I/O, and no join with the target graph, so ``target`` stays the
    name the snippet gives. The command line is kept as CMake wrote it, and
    split into words for display only: CMake does not shell-quote it, so the
    split is a guess and a line that cannot be split stays one word and
    raises a warning. Outputs are relative
    to the working directory and come with their sizes. Fields without a slot
    in :class:`~longpole.run.Command` are kept verbatim in ``extra``.

    Raises:
        SnippetFormatError: A required field is missing, a field has the wrong
            type, ``outputs`` and ``outputSizes`` differ in length, or the
            working directory is not an absolute path.
    """
    try:
        return _command(snippet, id=id, session=session, roots=roots)
    except (FieldError, ValueError) as exc:
        raise SnippetFormatError(f"snippet {id}: {exc}") from exc


def _command(
    snippet: Json, *, id: str, session: SessionKind, roots: PathRoots
) -> tuple[Command, tuple[str, ...]]:
    """Build a command, reporting bad fields as ``FieldError`` or ``ValueError``."""
    fields = Fields(snippet)
    warnings: list[str] = []
    role = fields.string("role")
    line = fields.optional_string("command")
    argv: tuple[str, ...] | None = None
    if line is not None and role != "build":
        try:
            argv = tuple(shlex.split(line))
        except ValueError:
            argv = (line,)
            warnings.append(f"{id}: the command line cannot be split into words, kept as one")
    working_dir = fields.string("workingDir")
    if not working_dir.startswith("/"):
        raise ValueError(f"working directory {working_dir!r} is not an absolute path")
    paths, sizes = fields.strings("outputs"), fields.integers("outputSizes")
    if len(paths) != len(sizes):
        raise FieldError(f"{len(paths)} outputs but {len(sizes)} output sizes")
    source = fields.optional_string("source")
    metrics = fields.optional_object("processMetrics")
    load = fields.optional_object("dynamicSystemInformation")
    command = Command(
        id=id,
        session=session,
        role=role,
        command_line=line if role != "build" else None,
        argv=argv,
        working_dir=roots.rooted(working_dir),
        result=fields.optional_int("result"),
        start_ms=fields.integer("timeStart"),
        duration_ms=fields.integer("duration"),
        outputs=tuple(
            Output(path=roots.rooted(path, base=working_dir), size=size)
            for path, size in zip(paths, sizes, strict=True)
        ),
        target=fields.optional_string("target"),
        source=roots.rooted(source, base=working_dir) if source is not None else None,
        language=fields.optional_string("language"),
        config=fields.optional_string("config") or None,
        test_name=fields.optional_string("testName"),
        metrics=_process_metrics(metrics) if metrics is not None else None,
        host_load=_host_load(load) if load is not None else None,
        extra={
            key: value
            for key, value in snippet.items()
            if key not in MAPPED_FIELDS and key != "version"
        },
    )
    return command, tuple(warnings)


def system_info_from_static(static: Json) -> SystemInfo:
    """Pick the typed subset out of an index's ``staticSystemInformation``.

    Every value may be ``null`` on a platform CMake cannot query, so nothing
    here is required. The whole object is kept in ``raw``.

    Raises:
        IndexFormatError: A field has the wrong type.
    """
    try:
        return _system_info(static)
    except FieldError as exc:
        raise IndexFormatError(f"staticSystemInformation: {exc}") from exc


def _system_info(static: Json) -> SystemInfo:
    """Convert ``staticSystemInformation``, reporting bad fields as ``FieldError``.

    Raises:
        FieldError: A field has the wrong type.
    """
    fields = Fields(static)
    return SystemInfo(
        os_name=fields.optional_string("OSName"),
        os_version=fields.optional_string("OSVersion"),
        hostname=fields.optional_string("hostname"),
        processor_name=fields.optional_string("processorName"),
        logical_cpus=fields.optional_int("numberOfLogicalCPU"),
        physical_cpus=fields.optional_int("numberOfPhysicalCPU"),
        total_memory_mib=fields.optional_int("totalPhysicalMemory"),
        raw=dict(static),
    )


def _data_version(fields: Fields) -> DataVersion:
    """Read the ``version`` object of an index or snippet.

    Raises:
        FieldError: ``version`` is missing or malformed.
    """
    version = fields.object("version")
    return DataVersion(major=version.integer("major"), minor=version.integer("minor"))


def _process_metrics(metrics: Json) -> ProcessMetrics:
    """Convert a ``processMetrics`` object.

    Raises:
        FieldError: A field is missing or not an integer.
    """
    fields = Fields(metrics)
    return ProcessMetrics(
        max_rss_kib=fields.integer("maxRSS"),
        user_time_us=fields.integer("userTime"),
        system_time_us=fields.integer("systemTime"),
    )


def _host_load(load: Json) -> HostLoad:
    """Convert a ``dynamicSystemInformation`` object.

    Raises:
        FieldError: A field is missing or not a number.
    """
    fields = Fields(load)
    return HostLoad(
        memory_used_before_kib=fields.number("beforeHostMemoryUsed"),
        memory_used_after_kib=fields.number("afterHostMemoryUsed"),
        load_average_before=fields.number("beforeCPULoadAverage"),
        load_average_after=fields.number("afterCPULoadAverage"),
    )
