"""What CMake recorded for one build, read into the run that the facts are written from.

A run describes one pass over a build tree: a build, the configure of its key,
and the test run and install that followed it, each as a session
(:meth:`longpole.store.Store.pass_for`). :func:`load` reads CMake's files of
the pass into a :class:`~longpole.run.Run`: one session per operation, one
command per snippet, the target graph of the configure's File API reply and
the test listing, with every path rooted.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from longpole.cmake import ctest, fileapi, snippets
from longpole.errors import FileApiError, SnippetFormatError, StoreFormatError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import BuildHeader, Manifest, Tree
from longpole.paths import PathRoots
from longpole.run import Command, Run, Session, TargetGraph, TestDefinition
from longpole.store import CTEST, FILEAPI, TREE, Operation, Pass, Store

_LOG = logging.getLogger(__name__)


def load(store: Store, build: Operation) -> Run:
    """Read CMake's files of the build's pass into a run.

    A configure, a ``tree.json``, a File API reply, a test listing or a content file
    that is missing or cannot be read costs the part it holds (targets, source and
    build directories and tests, labels) and a warning; the rest of the run stands. A
    snippet that cannot be read stops the whole read, since the store is then broken
    and must be fixed or pruned.
    """
    warnings: list[str] = []
    tree: Tree | None = None
    found = store.pass_for(build)
    configure = found.configure
    if configure is None:
        warnings.append(
            f"configure of {build.key} not recorded: reconfigure once; the run has no targets"
        )
    try:
        tree = store.tree(build.key)
        if tree is None:
            warnings.append(f"{build.key} has no {TREE}: the build tree and the tests are unknown")
    except StoreFormatError as exc:
        warnings.append(f"the build tree and the tests are unknown: {exc}")
    reply, written = _reply(configure, warnings)
    roots = _roots(tree, written)
    sessions: list[Session] = []
    commands: list[Command] = []
    operations = (found.configure, found.build, found.test, found.install)
    for operation in [op for op in operations if op is not None]:
        manifest = store.manifest(operation)
        session, read = _session(operation, manifest, roots, warnings)
        sessions.append(session)
        commands.extend(read)
    built = {c.config for c in commands if c.session == "build"} - {None}
    config = built.pop() if len(built) == 1 else None
    targets = TargetGraph()
    if configure is not None and reply is not None and written is not None:
        targets = _targets(configure, reply, written, commands, config, roots, warnings)
    tests = _tests(found, tree, config, roots, warnings)
    capture_warnings = [f"{s.operation}: {text}" for s in sessions for text in s.warnings]
    for warning in (*capture_warnings, *warnings):
        _LOG.warning("%s", warning)
    header = BuildHeader(build=build.path.name, key=build.key, tree=tree)
    return Run(
        header=header,
        roots=roots,
        sessions=tuple(sessions),
        targets=targets,
        commands=tuple(commands),
        tests=tests,
        warnings=tuple(warnings),
    )


def _reply(
    configure: Operation | None, warnings: list[str]
) -> tuple[fileapi.Reply | None, tuple[str, str] | None]:
    """The configure's File API reply and the source and build directories CMake gave it."""
    if configure is None:
        return None, None
    try:
        reply = fileapi.read_reply(configure.path / FILEAPI)
        if reply is None:
            warnings.append(f"{configure.id} has no File API reply: no targets")
            return None, None
        return reply, fileapi.codemodel_paths(reply)
    except FileApiError as exc:
        warnings.append(f"no targets: {exc}")
        return None, None


def _roots(tree: Tree | None, written: tuple[str, str] | None) -> PathRoots:
    """The roots as ``capture`` resolved them, and as the File API reply spells them."""
    written_source, written_build = written or (None, None)
    return PathRoots.of(
        build_dir=tree.build_dir if tree is not None else None,
        source_dir=tree.source_dir if tree is not None else None,
        build_spellings=[written_build],
        source_spellings=[written_source],
    )


def _session(
    operation: Operation,
    manifest: Manifest,
    roots: PathRoots,
    warnings: list[str],
) -> tuple[Session, tuple[Command, ...]]:
    """Commands are numbered in the order they started, the file name breaking ties.

    A command whose snippet names a trace file gets it when the file is in the
    operation's folder, and a warning when it is not.
    """
    documents: list[tuple[int, Path, Json]] = []
    for path in operation.snippet_paths():
        try:
            document = load_object(path)
            documents.append((Fields(document).integer("timeStart"), path, document))
        except FieldError as exc:
            raise SnippetFormatError(f"snippet file {path}: {exc}") from exc
    if not documents:
        raise SnippetFormatError(f"{operation.id} has no snippets")
    documents.sort(key=lambda found: found[:2])
    commands: list[Command] = []
    for position, (_, path, document) in enumerate(documents):
        try:
            command = snippets.command_from_snippet(
                document, id=f"{operation.kind}:{position}", session=operation.kind, roots=roots
            )
        except SnippetFormatError as exc:
            raise SnippetFormatError(f"snippet file {path}: {exc}") from exc
        name = command.extra.get("traceFile")
        if isinstance(name, str):
            trace = operation.path / name
            if snippets.inside_data_dir(name) and trace.is_file():
                command = replace(command, trace=trace)
            else:
                warnings.append(f"{command.id}: trace file {name} is not in {operation.id}")
        commands.append(command)
    start = min(c.start_ms for c in commands)
    end = max(c.start_ms + c.duration_ms for c in commands)
    session = Session(
        kind=operation.kind,
        operation=operation.id,
        start_ms=start,
        duration_ms=end - start,
        host=snippets.system_info_from_static(manifest.host) if manifest.host is not None else None,
        warnings=manifest.warnings,
        labels=manifest.labels,
    )
    return session, tuple(commands)


def _targets(
    configure: Operation,
    reply: fileapi.Reply,
    written: tuple[str, str],
    commands: list[Command],
    config: str | None,
    roots: PathRoots,
    warnings: list[str],
) -> TargetGraph:
    source_dir, build_dir = written
    labels = _labels(configure, commands, warnings)
    try:
        graph, found = fileapi.target_graph(
            reply,
            roots,
            source_dir=source_dir,
            build_dir=build_dir,
            labels=labels,
            configuration=config,
        )
    except FileApiError as exc:
        warnings.append(f"no targets: {exc}")
        return TargetGraph()
    warnings.extend(found)
    return graph


def _labels(
    configure: Operation, commands: list[Command], warnings: list[str]
) -> dict[str, tuple[str, ...]]:
    for command in commands:
        name = command.extra.get("cmakeContent")
        if command.session != "configure" or not isinstance(name, str):
            continue
        if not snippets.inside_data_dir(name):
            warnings.append(
                f"{command.id}: content path {name!r} leaves {configure.key}; "
                "target labels not read"
            )
            return {}
        path = configure.key_dir / name
        try:
            targets = Fields(load_object(path)).optional_object("targets") or {}
            found = Fields(targets)
            return {target: found.object(target).strings("labels") for target in targets}
        except (FieldError, OSError) as exc:
            warnings.append(f"{path.name}: target labels not read: {exc}")
            return {}
    return {}


def _tests(
    found: Pass,
    tree: Tree | None,
    config: str | None,
    roots: PathRoots,
    warnings: list[str],
) -> tuple[TestDefinition, ...]:
    if tree is None:
        return ()
    for operation in found.listings:
        try:
            listing = load_object(operation.path / CTEST)
            tests = ctest.tests_from_listing(listing, roots, build_dir=tree.build_dir)
        except (FieldError, OSError) as exc:
            warnings.append(f"{operation.id}: tests not read: {exc}")
            return ()
        # A listing of another configuration names other programs.
        if config is None or all(test.config in (None, config) for test in tests):
            return tests
    return ()
