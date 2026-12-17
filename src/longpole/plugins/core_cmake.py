"""The ``core.cmake`` plugin: stores CMake's own files at capture, reads them at assemble.

Everything CMake wrote for one index goes under
``<capture>/raw/core.cmake/``: the index, every snippet it listed (mirroring
CMake's data directory, with the content and trace files they point at) and,
after a configure, the File API reply. The helpers here name those places,
so the writer and the readers cannot disagree about the layout. At assemble
the plugin reads them back into the sessions and commands of the run.
"""

from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath

from longpole import __version__
from longpole.cmake import ctest, fileapi, snippets, tooling
from longpole.errors import CMakeToolError, SnippetFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import capture_time
from longpole.plugins.api import (
    PLUGIN_API_VERSION,
    AssembleContext,
    CaptureContext,
    CaptureInput,
)
from longpole.run import Command, Host, RunRecords, Session, TargetGraph, TestDefinition

ID = "core.cmake"

_LISTING_HOOKS = ("postGenerate", "postCMakeBuild")
"""Hooks after which the tests can be listed: once configured, and once built."""


_HOST_FIELDS = frozenset(
    {
        "OSName",
        "OSVersion",
        "hostname",
        "processorName",
        "numberOfLogicalCPU",
        "numberOfPhysicalCPU",
        "totalPhysicalMemory",
    }
)
"""Keys of ``staticSystemInformation`` that have a field of :class:`~longpole.run.Host`."""


def raw_dir(capture: Path) -> Path:
    """Where a capture directory keeps this plugin's files."""
    return capture / "raw" / ID


def index_path(raw: Path) -> Path:
    """The copy of CMake's index."""
    return raw / "index.json"


def data_dir(raw: Path) -> Path:
    """The copy of CMake's data directory: the snippets, at the paths the index names."""
    return raw / "data"


def reply_dir(raw: Path) -> Path:
    """The copy of the File API reply, existing or not."""
    return raw / "fileapi"


def ctest_path(raw: Path) -> Path:
    """The test listing ``ctest --show-only`` gave, existing or not."""
    return raw / "ctest.json"


def copy_index(
    index: Path, source_data: Path, raw: Path, *, snippets: tuple[str, ...]
) -> tuple[str, ...]:
    """Copy an index and what it lists into ``raw``.

    What it lists is the ``snippets`` named, then each file the snippets or the index
    point at: ``cmakeContent`` and ``traceFile`` of a snippet, ``trace`` of
    the index. They are copied once each, to the same relative path under
    ``data/``. ``source_data`` is CMake's data directory, the place all those
    paths are relative to; ``raw`` is created if needed. Files are copied,
    not moved: CMake deletes the originals itself once the callback returns.
    Returns warnings, one per referenced file that is missing or points
    outside the data directory; the capture is usable without it.

    Raises:
        FileNotFoundError: The index or a snippet is missing.
        FieldError: The index is not a JSON object or its ``trace`` is not a string.
        ValueError: A snippet name is absolute or climbs out with ``..``.
        OSError: A file cannot be copied.
    """
    trace = Fields(load_object(index)).optional_string("trace")
    target = data_dir(raw)
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(index, index_path(raw))
    warnings: list[str] = []
    referenced: dict[str, None] = {}  # ordered set: one copy per file, warnings stay in order
    for name in snippets:
        if not _inside_data_dir(name):
            raise ValueError(f"snippet {name!r} is not inside the data directory")
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_data / name, destination)
        try:
            snippet = Fields(load_object(destination))
            for key in ("cmakeContent", "traceFile"):
                path = snippet.optional_string(key)
                if path is not None:
                    referenced[path] = None
        except FieldError as exc:
            warnings.append(f"{name}: cannot look for the files it references: {exc}")
    if trace is not None:
        referenced[trace] = None
    for path in referenced:
        warning = _copy_referenced(source_data, target, path)
        if warning is not None:
            warnings.append(warning)
    return tuple(warnings)


def copy_reply(source_reply: Path, raw: Path) -> None:
    """Copy a File API reply directory into ``raw``.

    Raises:
        OSError: A file cannot be copied.
    """
    shutil.copytree(source_reply, reply_dir(raw), dirs_exist_ok=True)


def _inside_data_dir(path: str) -> bool:
    """Whether a path from CMake's data stays under the data directory: relative, no ``..``."""
    parts = PurePosixPath(path)
    return not parts.is_absolute() and ".." not in parts.parts


def _copy_referenced(source_data: Path, target: Path, path: str) -> str | None:
    """Copy one file a snippet or the index points at; the warning says why not.

    Paths in CMake's data are relative to its data directory. An absolute
    path or one climbing out of it is not copied: the capture must not read
    from or write to places the data directory does not own.
    """
    if not _inside_data_dir(path):
        return f"{path}: not inside the data directory, not copied"
    source = source_data / path
    if not source.is_file():
        return f"{path}: referenced but missing, not copied"
    (target / path).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target / path)
    return None


class CMakeCapture:
    """Plugin that stores CMake's own files and turns them into the records of a run.

    At capture it stores the index, the snippets and the File API reply; at
    assemble it makes one session per selected capture and one command per
    snippet, and hands them over as the run's records.

    Attributes:
        id: Plugin id, the directory name under ``raw/``.
        version: Version that wrote a capture; longpole's own.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ()

    def capture(self, ctx: CaptureContext) -> tuple[str, ...]:
        """Copy the index, its snippets and, at ``postGenerate``, the File API reply.

        After a configure and after a build the tests are listed too, into
        ``ctest.json``. That is a warning, not a failure, when ``ctest``
        cannot be run: the steps are worth more than the listing.

        Raises:
            FileNotFoundError: The index or a snippet it lists is missing.
            OSError: A file cannot be copied.
        """
        # The reply is rewritten by every generate, so the copy taken right after
        # one describes the tree every build until the next configure runs on.
        reply = fileapi.reply_dir(ctx.build_dir)
        warnings = copy_index(ctx.index, ctx.data_dir, ctx.raw_dir, snippets=ctx.snippets)
        if ctx.hook == "postGenerate" and reply.is_dir():
            copy_reply(reply, ctx.raw_dir)
        if ctx.hook in _LISTING_HOOKS:
            warnings += _list_tests(ctx)
        return warnings

    def assemble(self, ctx: AssembleContext) -> tuple[str, ...]:
        """Hand over the sessions and commands of the selected captures as the run's records.

        Raises:
            FileNotFoundError: An index or a snippet of a capture is missing.
            IndexFormatError: An index is not v1 data.
            SnippetFormatError: A snippet is not v1 data.
        """
        sessions: list[Session] = []
        commands: list[Command] = []
        warnings: list[str] = []
        for capture in ctx.captures:
            session, found, notes = _session(capture, ctx)
            sessions.append(session)
            commands.extend(found)
            warnings.extend(notes)
        targets, found = _targets(ctx, commands)
        warnings.extend(found)
        tests = _tests(ctx)
        ctx.set_records(
            RunRecords(
                sessions=tuple(sessions),
                targets=targets,
                commands=tuple(commands),
                tests=tests,
            )
        )
        warnings.extend(_attach(ctx, commands))
        return tuple(warnings)


def _session(
    capture: CaptureInput, ctx: AssembleContext
) -> tuple[Session, tuple[Command, ...], tuple[str, ...]]:
    """Read one capture into its session, its commands and their warnings.

    Raises:
        FileNotFoundError: The index or a snippet is missing.
        IndexFormatError: The index is not v1 data.
        SnippetFormatError: A snippet is not v1 data.
    """
    index = snippets.read_index(
        index_path(capture.raw_dir), data_dir=data_dir(capture.raw_dir), validate_schema=False
    )
    commands: list[Command] = []
    warnings: list[str] = []
    for position, path in enumerate(index.snippet_paths):
        try:
            document = load_object(path)
        except FieldError as exc:
            raise SnippetFormatError(f"snippet file {path}: {exc}") from exc
        command, found = snippets.command_from_snippet(
            document,
            id=f"{capture.kind}:{position}",
            session=capture.kind,
            roots=ctx.roots,
        )
        commands.append(command)
        warnings.extend(found)
    if commands:
        start = min(c.start_ms for c in commands)
        end = max(c.start_ms + c.duration_ms for c in commands)
    else:  # an index can list nothing; the capture time is the best guess left
        start = round(capture_time(capture.capture_id).timestamp() * 1000)
        end = start
    host = None
    if index.system is not None:
        system = index.system
        host = Host(
            os_name=system.os_name,
            os_version=system.os_version,
            hostname=system.hostname,
            processor_name=system.processor_name,
            logical_cpus=system.logical_cpus,
            physical_cpus=system.physical_cpus,
            total_memory_mib=system.total_memory_mib,
            extra={k: v for k, v in system.raw.items() if k not in _HOST_FIELDS},
        )
    session = Session(
        kind=capture.kind,
        capture=capture.capture_id,
        hook=capture.manifest.hook,
        data_version=index.version,
        start_ms=start,
        duration_ms=end - start,
        environment=capture.manifest.environment,
        host=host,
    )
    return session, tuple(commands), tuple(warnings)


def _capture_of(ctx: AssembleContext, kind: str) -> CaptureInput | None:
    """The selected capture of a kind, if there is one."""
    return next((capture for capture in ctx.captures if capture.kind == kind), None)


def _targets(ctx: AssembleContext, commands: list[Command]) -> tuple[TargetGraph, tuple[str, ...]]:
    """The target graph of the configure capture's File API reply, labels included.

    Raises:
        FileApiError: The reply lacks a field the File API promises.
    """
    configure = _capture_of(ctx, "configure")
    if configure is None:
        return TargetGraph(), ()
    reply = fileapi.read_reply(reply_dir(configure.raw_dir))
    if reply is None:
        return TargetGraph(), (
            f"configure capture {configure.capture_id} has no File API reply: no targets",
        )
    source_dir, build_dir = fileapi.codemodel_paths(reply)
    labels, notes = _labels(configure, commands)
    graph, found = fileapi.target_graph(
        reply, ctx.roots, source_dir=source_dir, build_dir=build_dir, labels=labels
    )
    return graph, (*notes, *found)


def _content_files(capture: CaptureInput, commands: list[Command]) -> list[Path]:
    """The CMake content files the capture's configure and generate snippets point at."""
    paths: list[Path] = []
    for command in commands:
        name = command.extra.get("cmakeContent")
        if command.session == capture.kind and isinstance(name, str):
            path = data_dir(capture.raw_dir) / name
            if path not in paths:
                paths.append(path)
    return paths


def _labels(
    capture: CaptureInput, commands: list[Command]
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Target labels by target name, from the first content file that is there."""
    for path in _content_files(capture, commands):
        if not path.is_file():
            continue
        try:
            targets = Fields(load_object(path)).optional_object("targets") or {}
            found = Fields(targets)
            return {name: found.object(name).strings("labels") for name in targets}, ()
        except FieldError as exc:
            return {}, (f"{path.name}: target labels not read: {exc}",)
    return {}, ()


def _tests(ctx: AssembleContext) -> tuple[TestDefinition, ...]:
    """The test listing of the newest selected configure or build capture that has one.

    Newest means the latest capture id, whatever the pipeline order is.

    Raises:
        CMakeToolError: The listing lacks a field ``ctest`` promises.
    """
    for capture in sorted(ctx.captures, key=lambda c: c.capture_id, reverse=True):
        listing = ctest_path(capture.raw_dir)
        if capture.kind in ("configure", "build") and listing.is_file():
            return ctest.tests_from_listing(
                load_object(listing), ctx.roots, build_dir=capture.manifest.build_dir
            )
    return ()


def _attach(ctx: AssembleContext, commands: list[Command]) -> list[str]:
    """Point the run at the files commands produced: compile traces, then CMake content."""
    warnings: list[str] = []
    for command in commands:
        name = command.extra.get("traceFile")
        capture = _capture_of(ctx, command.session)
        if not isinstance(name, str) or capture is None:
            continue
        file = data_dir(capture.raw_dir) / name
        if file.is_file():
            ctx.attach(file, kind="cmake-compile-trace", command=command.id)
        else:
            warnings.append(f"{command.id}: trace file {name} is not in the capture")
    configure = _capture_of(ctx, "configure")
    if configure is not None:
        for file in _content_files(configure, commands):
            if file.is_file():
                ctx.attach(file, kind="cmake-content")
    return warnings


def _list_tests(ctx: CaptureContext) -> tuple[str, ...]:
    """Write ``ctest.json`` for the build tree; the warning says why it is missing.

    Before a build, a test whose executable does not exist yet has no
    command in the listing, so the listing is taken again after the build.
    """
    ctest = tooling.read_cache(ctx.build_dir).ctest_command
    if ctest is None:
        return ("tests not listed: the build cache names no ctest",)
    try:
        listing = tooling.ctest_show_only(ctest, ctx.build_dir)
    except CMakeToolError as exc:
        return (f"tests not listed: ctest --show-only failed: {exc}",)
    ctest_path(ctx.raw_dir).write_text(listing, encoding="utf-8")
    return ()


PLUGIN = CMakeCapture()
