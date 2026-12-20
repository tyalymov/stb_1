"""The ``core.cmake`` plugin: reads CMake's files of a pass into the records of a run.

The callback stores CMake's files (:mod:`longpole.capture`) by operation; at
assemble this plugin reads those of one pass back into the sessions and commands
of the run.
"""

from __future__ import annotations

from pathlib import Path

from longpole import __version__
from longpole.cmake import ctest, fileapi, snippets
from longpole.errors import SnippetFormatError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import Environment
from longpole.plugins.api import PLUGIN_API_VERSION, AssembleContext, CaptureInput
from longpole.run import Command, Host, RunRecords, Session, TargetGraph, TestDefinition
from longpole.store import CTEST, FILEAPI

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
    """Plugin that turns CMake's files of a pass into the records of a run.

    It makes one session per operation of the pass and one command per snippet,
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
        """Hand over the sessions and commands of the pass as the run's records.

        Raises:
            SnippetFormatError: A snippet is not v1 data.
            IndexFormatError: The host in a manifest has a field of the wrong type.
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
    """Read one operation into its session, its commands and their warnings.

    Commands are numbered in the order they started, the file name breaking ties.

    Raises:
        SnippetFormatError: A snippet is not v1 data.
        IndexFormatError: The host in the manifest has a field of the wrong type.
    """
    documents: list[Json] = []
    for path in capture.operation.snippet_paths():
        try:
            documents.append(load_object(path))
        except FieldError as exc:
            raise SnippetFormatError(f"snippet file {path}: {exc}") from exc
    documents.sort(key=_start)
    commands: list[Command] = []
    warnings: list[str] = []
    for position, document in enumerate(documents):
        command, found = snippets.command_from_snippet(
            document,
            id=f"{capture.kind}:{position}",
            session=capture.kind,
            roots=ctx.roots,
        )
        commands.append(command)
        warnings.extend(found)
    start = min(c.start_ms for c in commands)
    end = max(c.start_ms + c.duration_ms for c in commands)
    host = None
    if capture.manifest.host is not None:
        system = snippets.system_info_from_static(capture.manifest.host)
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
    tree = ctx.tree
    session = Session(
        kind=capture.kind,
        capture=capture.operation.id,
        hook=capture.manifest.hook,
        data_version=snippets.data_version(documents[0]),
        start_ms=start,
        duration_ms=end - start,
        environment=Environment(
            cmake_version=tree.cmake_version if tree else None,
            generator=tree.generator if tree else None,
        ),
        host=host,
    )
    return session, tuple(commands), tuple(warnings)


def _start(document: Json) -> int:
    """A snippet's ``timeStart``, or 0 when it has none; the command then fails with the field.

    Sorting must not raise, so a snippet without a start sorts first and the
    error comes from :func:`~longpole.cmake.snippets.command_from_snippet`, which
    names the snippet.
    """
    start = document.get("timeStart")
    return start if isinstance(start, int) else 0


def _capture_of(ctx: AssembleContext, kind: str) -> CaptureInput | None:
    """The operation of a kind in the pass, if there is one."""
    return next((capture for capture in ctx.captures if capture.kind == kind), None)


def _targets(ctx: AssembleContext, commands: list[Command]) -> tuple[TargetGraph, tuple[str, ...]]:
    """The target graph of the configure's File API reply, labels included.

    Raises:
        FileApiError: The reply lacks a field the File API promises.
    """
    configure = _capture_of(ctx, "configure")
    if configure is None:
        return TargetGraph(), ()
    reply = fileapi.read_reply(configure.operation.path / FILEAPI)
    if reply is None:
        return TargetGraph(), (f"{configure.operation.id} has no File API reply: no targets",)
    source_dir, build_dir = fileapi.codemodel_paths(reply)
    labels, notes = _labels(configure, commands)
    graph, found = fileapi.target_graph(
        reply, ctx.roots, source_dir=source_dir, build_dir=build_dir, labels=labels
    )
    return graph, (*notes, *found)


def _content_files(capture: CaptureInput, commands: list[Command]) -> list[Path]:
    """The CMake content files the operation's snippets point at, in its key's folder."""
    paths: list[Path] = []
    for command in commands:
        name = command.extra.get("cmakeContent")
        if command.session == capture.kind and isinstance(name, str):
            path = capture.operation.key_dir / name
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
    """The test listing of the configure or the build of the pass, the build's when both have one.

    Raises:
        CMakeToolError: The listing lacks a field ``ctest`` promises.
    """
    for kind in ("build", "configure"):
        capture = _capture_of(ctx, kind)
        if capture is None or ctx.tree is None:
            continue
        listing = capture.operation.path / CTEST
        if listing.is_file():
            return ctest.tests_from_listing(
                load_object(listing), ctx.roots, build_dir=ctx.tree.build_dir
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
        file = capture.operation.path / name
        if file.is_file():
            ctx.attach(file, kind="cmake-compile-trace", command=command.id)
        else:
            warnings.append(f"{command.id}: trace file {name} is not in {capture.operation.id}")
    configure = _capture_of(ctx, "configure")
    if configure is not None:
        for file in _content_files(configure, commands):
            if file.is_file():
                ctx.attach(file, kind="cmake-content")
    return warnings


PLUGIN = CMakeReader()
