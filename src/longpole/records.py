from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from longpole.cmake import ctest, fileapi, snippets
from longpole.errors import FileApiError, SnippetFormatError, StoreFormatError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import BuildHeader, Manifest, Tree
from longpole.paths import PathRoots, stays_inside
from longpole.run import Command, Run, Session, TargetGraph, TestDefinition
from longpole.store import CTEST, FILEAPI, TREE, Operation, Pass, Store

_LOG = logging.getLogger(__name__)


def load(store: Store, build: Operation) -> Run:
    """An unreadable manifest or snippet stops the read.

    A missing configure, ``tree.json`` or File API reply, or an unreadable ``tree.json``, reply,
    ``ctest.json`` or content file, adds a warning and omits its part.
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
            warnings.append(
                f"{build.key} has no {TREE}: the source and build directories and the tests "
                "are unknown"
            )
    except StoreFormatError as exc:
        warnings.append(f"the source and build directories and the tests are unknown: {exc}")
    reply = _reply(configure, warnings)
    source_dir = tree.source_dir if tree is not None else None
    build_dir = tree.build_dir if tree is not None else None
    # The reply's spelling of a directory counts only beside the resolved one: without that,
    # ``root_spellings`` has nothing to join a relative path to.
    roots = PathRoots.of(
        source=[source_dir, reply.source_dir if reply and source_dir else None],
        build=[build_dir, reply.build_dir if reply and build_dir else None],
    )
    sessions: list[Session] = []
    commands: list[Command] = []
    operations = (found.configure, found.build, found.test, found.install)
    for operation in [op for op in operations if op is not None]:
        manifest = store.manifest(operation)
        session, read = _session(operation, manifest, roots, warnings)
        sessions.append(session)
        commands.extend(read)
    built = {c.config for c in commands if c.session == "build"} - {None}
    tested = {c.config for c in commands if c.session == "test"} - {None}
    # A build with nothing to do names no configuration.
    configs = built or tested
    config = configs.pop() if len(configs) == 1 else None
    targets = TargetGraph()
    if configure is not None and reply is not None:
        targets = _targets(configure, reply, commands, config, roots, warnings)
    tests = _tests(store, found, tree, config, roots, warnings)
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


def _reply(configure: Operation | None, warnings: list[str]) -> fileapi.Reply | None:
    if configure is None:
        return None
    try:
        reply = fileapi.read_reply(configure.path / FILEAPI)
    except FileApiError as exc:
        warnings.append(f"no targets: {exc}")
        return None
    if reply is None:
        warnings.append(f"{configure.id} has no File API reply: no targets")
    return reply


def _session(
    operation: Operation,
    manifest: Manifest,
    roots: PathRoots,
    warnings: list[str],
) -> tuple[Session, tuple[Command, ...]]:
    documents: list[tuple[int, Path, Json]] = []
    for path in operation.snippet_paths():
        try:
            document = load_object(path)
            documents.append((Fields(document).integer("timeStart"), path, document))
        except (FieldError, OSError) as exc:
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
            if stays_inside(name) and trace.is_file():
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
    commands: list[Command],
    config: str | None,
    roots: PathRoots,
    warnings: list[str],
) -> TargetGraph:
    labels = _labels(configure, commands, warnings)
    try:
        graph, found = fileapi.target_graph(reply, roots, labels=labels, configuration=config)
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
        if not stays_inside(name):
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
    store: Store,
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
            # A listing of another configuration names other programs.
            if config and store.manifest(operation).listing_config not in (None, config):
                continue
            listing = load_object(operation.path / CTEST)
            return ctest.tests_from_listing(listing, roots, build_dir=tree.build_dir)
        except (FieldError, OSError, StoreFormatError) as exc:
            warnings.append(f"{operation.id}: tests not read: {exc}")
            return ()
    return ()
