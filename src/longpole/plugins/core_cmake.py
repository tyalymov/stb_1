"""The ``core.cmake`` plugin: reads CMake's files in a capture into the records of a run.

The callback stores CMake's files (:mod:`longpole.capture`); at assemble this
plugin reads them back into the sessions and commands of the run.
"""

from __future__ import annotations

from pathlib import Path

from longpole import __version__
from longpole.capture import ctest_path, data_dir, index_path, reply_dir
from longpole.cmake import ctest, fileapi, snippets
from longpole.errors import SnippetFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import capture_time
from longpole.plugins.api import PLUGIN_API_VERSION, AssembleContext, CaptureInput
from longpole.run import Command, Host, RunRecords, Session, TargetGraph, TestDefinition

ID = "core.cmake"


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


class CMakeReader:
    """Plugin that turns CMake's files in the selected captures into the records of a run.

    It makes one session per selected capture and one command per snippet,
    and hands them over as the run's records.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ()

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


PLUGIN = CMakeReader()
