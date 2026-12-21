"""The records of one build: what CMake recorded for it, read into the run plugins work on.

A run describes one pass over a build tree: a build, the configure of its key,
and the test run and install that followed it, each as a session
(:meth:`longpole.store.Store.pass_for`). :func:`select` picks the pass and
:func:`load` reads CMake's files of it into a :class:`~longpole.run.Run`: one
session per operation, one command per snippet, the target graph of the
configure's File API reply and the test listing, with every path rooted.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from pathlib import Path

from longpole import __version__
from longpole.cmake import ctest, fileapi, snippets
from longpole.errors import CMakeToolError, FileApiError, SnippetFormatError, UsageError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import BuildHeader, Environment, Manifest, Tree
from longpole.paths import PathRoots
from longpole.run import Command, Host, Run, Session, SessionKind, TargetGraph, TestDefinition
from longpole.store import CTEST, FILEAPI, TREE, Operation, Store

_LOG = logging.getLogger(__name__)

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

_LISTED_BY: tuple[SessionKind, ...] = ("build", "configure")
"""Operations whose test listing the run takes, the first one that has it."""


@dataclass(frozen=True, kw_only=True)
class Selection:
    """The operations that make one run.

    Attributes:
        build: The build of the pass, or ``None`` when the store has no build.
        tree: The build tree of the pass, or ``None`` when there is no pass.
        operations: The operations with their session kind, in pipeline order,
            at most one per kind.
        warnings: Things the reader of the run should know, in the order found.
    """

    build: Operation | None
    tree: Tree | None
    operations: tuple[tuple[SessionKind, Operation], ...]
    warnings: tuple[str, ...]

    @property
    def build_dir(self) -> str | None:
        """The build tree of the pass, or ``None``."""
        return self.tree.build_dir if self.tree is not None else None

    def operation(self, kind: SessionKind) -> Operation | None:
        """The operation of a kind in the pass, if there is one."""
        return next((op for found, op in self.operations if found == kind), None)


def select(store: Store, build_ref: str) -> Selection:
    """Pick the pass of the build ``build_ref`` names (:meth:`Store.find_build`).

    ``latest`` in a store without a build gives a selection with a warning, not an
    error; the warning says whether the store holds anything else. A build whose
    configure or ``tree.json`` was not recorded gives a pass without it and a warning.

    Raises:
        UnknownReferenceError: ``build_ref`` names no single build.
        SnippetFormatError: A snippet of a test run is not a JSON object.
    """
    build = store.find_build(build_ref)
    if build is None:
        warning = f"no build recorded in {store.root}"
        if store.keys():
            # The callback works here, so the PATH is not the cause: the build was never
            # run, or it was a plain ninja or make run that no hook has delivered yet.
            warning += "; it holds other operations, such as a configure or a test run"
        _LOG.warning("%s", warning)
        return Selection(build=None, tree=None, operations=(), warnings=(warning,))
    found = store.pass_for(build)
    tree = store.tree(build.key)
    warnings: list[str] = []
    if found.configure is None:
        warnings.append(
            f"configure of {build.key} not recorded: reconfigure once; the run has no targets"
        )
    if tree is None:
        warnings.append(f"{build.key} has no {TREE}: the build tree and the tests are unknown")
    for warning in warnings:
        _LOG.warning("%s", warning)
    chosen: list[tuple[SessionKind, Operation | None]] = [
        ("configure", found.configure),
        ("build", found.build),
        ("test", found.test),
        ("install", found.install),
    ]
    return Selection(
        build=build,
        tree=tree,
        operations=tuple((kind, op) for kind, op in chosen if op is not None),
        warnings=tuple(warnings),
    )


def load(store: Store, selection: Selection, *, repo_root: Path | None) -> Run:
    """Read CMake's files of the pass into a run.

    A File API reply, a test listing or a content file that cannot be read
    costs the part it holds (targets and source directory, tests, labels) and
    a warning; the rest of the run stands. A snippet that cannot be read stops
    the whole read, since the store is then broken and must be fixed or pruned.

    Raises:
        UsageError: ``repo_root`` does not contain the source directory.
        SnippetFormatError: A snippet is not JSON or not v1 data; the message
            names the file.
        StoreFormatError: A manifest of the pass is malformed.
    """
    warnings: list[str] = []
    configure = selection.operation("configure")
    reply, written = _reply(configure, warnings)
    roots, source_dir, source_root = _roots(selection, written, repo_root)
    sessions: list[Session] = []
    commands: list[Command] = []
    labels: dict[str, None] = {}
    for kind, operation in selection.operations:
        manifest = store.manifest(operation)
        labels.update(dict.fromkeys(manifest.labels))
        session, found = _session(kind, operation, manifest, selection.tree, roots, warnings)
        sessions.append(session)
        commands.extend(found)
    targets = TargetGraph()
    if configure is not None and reply is not None and written is not None:
        targets = _targets(configure, reply, written, commands, roots, warnings)
    tests = _tests(selection, roots, warnings)
    for warning in warnings:
        _LOG.warning("%s", warning)
    build = selection.build
    header = BuildHeader(
        build=build.name if build is not None else None,
        key=build.key if build is not None else None,
        tree=selection.tree,
        source_dir=source_dir,
        source_root=source_root,
        labels=tuple(labels),
        tool_version=__version__,
    )
    return Run(
        header=header,
        roots=roots,
        sessions=tuple(sessions),
        targets=targets,
        commands=tuple(commands),
        tests=tests,
        warnings=(*selection.warnings, *warnings),
    )


def _reply(
    configure: Operation | None, warnings: list[str]
) -> tuple[fileapi.Reply | None, tuple[str, str] | None]:
    """The configure's File API reply and the source and build directories CMake gave it.

    A missing or unreadable reply gives ``None`` and a warning.
    """
    if configure is None:
        return None, None
    try:
        reply = fileapi.read_reply(configure.path / FILEAPI)
        if reply is None:
            warnings.append(f"{configure.id} has no File API reply: no targets")
            return None, None
        return reply, fileapi.codemodel_paths(reply)
    except FileApiError as exc:
        warnings.append(f"no targets and no source directory: {exc}")
        return None, None


def _roots(
    selection: Selection, written: tuple[str, str] | None, repo_root: Path | None
) -> tuple[PathRoots, str | None, str | None]:
    """The path roots of the run, its source directory and its source root.

    The build root is the tree. The source directory is the top directory of
    the File API reply; without one it is unknown. The source root, which
    ``source`` paths are relative to, is ``repo_root`` when given and the
    source directory otherwise. Both are returned resolved; the roots keep the
    spellings CMake used too, for matching.

    Raises:
        UsageError: ``repo_root`` does not contain the source directory.
    """
    written_source, written_build = written if written is not None else (None, None)
    source_dir = os.path.realpath(written_source) if written_source is not None else None
    if repo_root is None:
        source_root, written_root = source_dir, written_source
    else:
        source_root, written_root = os.path.realpath(repo_root), str(repo_root)
        if source_dir is not None and not Path(source_dir).is_relative_to(source_root):
            raise UsageError(
                f"--repo-root {repo_root} does not contain the source directory {source_dir}"
            )
    roots = PathRoots.of(
        build_dir=selection.build_dir,
        source_root=written_root,
        build_spellings=[written_build] if written_build is not None else (),
    )
    return roots, source_dir, source_root


def _session(
    kind: SessionKind,
    operation: Operation,
    manifest: Manifest,
    tree: Tree | None,
    roots: PathRoots,
    warnings: list[str],
) -> tuple[Session, tuple[Command, ...]]:
    """Read one operation into its session and its commands.

    Commands are numbered in the order they started, the file name breaking ties.
    A command whose snippet names a trace file gets it when the file is in the
    operation's folder, and a warning when it is not.

    Raises:
        SnippetFormatError: A snippet is not v1 data, or the operation has none; the
            message names the file or the operation.
        StoreFormatError: The host in the manifest has a field of the wrong type.
    """
    documents: list[tuple[Path, Json]] = []
    for path in operation.snippet_paths():
        try:
            documents.append((path, load_object(path)))
        except FieldError as exc:
            raise SnippetFormatError(f"snippet file {path}: {exc}") from exc
    if not documents:
        raise SnippetFormatError(f"{operation.id} has no snippets")
    documents.sort(key=lambda found: _start(found[1]))
    commands: list[Command] = []
    for position, (path, document) in enumerate(documents):
        try:
            command, found = snippets.command_from_snippet(
                document, id=f"{kind}:{position}", session=kind, roots=roots
            )
        except SnippetFormatError as exc:
            raise SnippetFormatError(f"snippet file {path}: {exc}") from exc
        warnings.extend(found)
        name = command.extra.get("traceFile")
        if isinstance(name, str):
            trace = operation.path / name
            if trace.is_file():
                command = replace(command, trace=trace)
            else:
                warnings.append(f"{command.id}: trace file {name} is not in {operation.id}")
        commands.append(command)
    first_path, first = documents[0]
    try:
        data_version = snippets.data_version(first)
    except SnippetFormatError as exc:
        raise SnippetFormatError(f"snippet file {first_path}: {exc}") from exc
    start = min(c.start_ms for c in commands)
    end = max(c.start_ms + c.duration_ms for c in commands)
    session = Session(
        kind=kind,
        capture=operation.id,
        hook=manifest.hook,
        data_version=data_version,
        start_ms=start,
        duration_ms=end - start,
        environment=Environment(
            cmake_version=tree.cmake_version if tree else None,
            generator=tree.generator if tree else None,
        ),
        host=_host(manifest.host) if manifest.host is not None else None,
    )
    return session, tuple(commands)


def _start(document: Json) -> int:
    """A snippet's ``timeStart``, or 0 when it has none; the command then fails with the field.

    Sorting must not raise, so a snippet without a start sorts first and the
    error comes from :func:`~longpole.cmake.snippets.command_from_snippet`, which
    names the snippet.
    """
    start = document.get("timeStart")
    return start if isinstance(start, int) else 0


def _host(static: Json) -> Host:
    """The machine as the manifest describes it.

    Raises:
        StoreFormatError: A field has the wrong type.
    """
    system = snippets.system_info_from_static(static)
    return Host(
        os_name=system.os_name,
        os_version=system.os_version,
        hostname=system.hostname,
        processor_name=system.processor_name,
        logical_cpus=system.logical_cpus,
        physical_cpus=system.physical_cpus,
        total_memory_mib=system.total_memory_mib,
        extra={k: v for k, v in system.raw.items() if k not in _HOST_FIELDS},
    )


def _targets(
    configure: Operation,
    reply: fileapi.Reply,
    written: tuple[str, str],
    commands: list[Command],
    roots: PathRoots,
    warnings: list[str],
) -> TargetGraph:
    """The target graph of the configure's File API reply, labels included.

    A reply that lacks a promised field gives no targets and a warning.
    """
    source_dir, build_dir = written
    labels = _labels(configure, commands, warnings)
    try:
        graph, found = fileapi.target_graph(
            reply, roots, source_dir=source_dir, build_dir=build_dir, labels=labels
        )
    except FileApiError as exc:
        warnings.append(f"no targets: {exc}")
        return TargetGraph()
    warnings.extend(found)
    return graph


def _labels(
    configure: Operation, commands: list[Command], warnings: list[str]
) -> dict[str, tuple[str, ...]]:
    """Target labels by target name, from the first content file of the configure that is there.

    The snippets name the content file relative to the key's folder. One that
    cannot be read gives no labels and a warning.
    """
    for command in commands:
        name = command.extra.get("cmakeContent")
        if command.session != "configure" or not isinstance(name, str):
            continue
        path = configure.key_dir / name
        if not path.is_file():
            continue
        try:
            targets = Fields(load_object(path)).optional_object("targets") or {}
            found = Fields(targets)
            return {target: found.object(target).strings("labels") for target in targets}
        except FieldError as exc:
            warnings.append(f"{path.name}: target labels not read: {exc}")
            return {}
    return {}


def _tests(
    selection: Selection, roots: PathRoots, warnings: list[str]
) -> tuple[TestDefinition, ...]:
    """The test listing of the build of the pass, else the configure's.

    A listing that cannot be read gives no tests and a warning.
    """
    build_dir = selection.build_dir
    if build_dir is None:
        return ()
    for kind in _LISTED_BY:
        operation = selection.operation(kind)
        if operation is None or not (operation.path / CTEST).is_file():
            continue
        try:
            listing = load_object(operation.path / CTEST)
            return ctest.tests_from_listing(listing, roots, build_dir=build_dir)
        except (FieldError, CMakeToolError) as exc:
            warnings.append(f"{operation.id}: tests not read: {exc}")
            return ()
    return ()
