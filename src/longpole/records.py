"""The records of one build: what CMake recorded for it, read into the run plugins work on.

A run describes one pass over a build tree: a build, the configure of its key,
and the test run and install that followed it, each as a session
(:meth:`longpole.store.Store.pass_for`). :func:`load` reads CMake's files of
the pass into a :class:`~longpole.run.Run`: one session per operation, one
command per snippet, the target graph of the configure's File API reply and
the test listing, with every path rooted.
"""

from __future__ import annotations

import logging
import os
from dataclasses import replace
from pathlib import Path

from longpole import __version__
from longpole.cmake import ctest, fileapi, snippets
from longpole.errors import CMakeToolError, FileApiError, SnippetFormatError, UsageError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import BuildHeader, Manifest, Tree
from longpole.paths import PathRoots
from longpole.run import (
    Command,
    Run,
    Session,
    SessionKind,
    TargetGraph,
    TestDefinition,
    capture_warnings,
)
from longpole.store import CTEST, FILEAPI, TREE, Operation, Pass, Store

_LOG = logging.getLogger(__name__)


def load(store: Store, build: Operation | None, *, repo_root: Path | None) -> Run:
    """Read CMake's files of the build's pass into a run.

    ``None``, a store without a build, gives an empty run with a warning that says
    whether the store holds anything else. A configure, a ``tree.json``, a File API
    reply, a test listing or a content file that is missing or cannot be read costs
    the part it holds (targets and source directory, build directory and tests,
    labels) and a warning; the rest of the run stands. A snippet that cannot be read
    stops the whole read, since the store is then broken and must be fixed or pruned.

    Raises:
        UsageError: ``repo_root`` does not contain the source directory.
        SnippetFormatError: A snippet is not JSON or not v1 data; the message
            names the file.
        StoreFormatError: A manifest of the pass is malformed.
    """
    warnings: list[str] = []
    found: Pass | None = None
    tree: Tree | None = None
    if build is None:
        warning = f"no build recorded in {store.root}"
        if store.operations():
            # The callback works here, so the PATH is not the cause: the build was never
            # run, or it was a plain ninja or make run that no hook has delivered yet.
            warning += "; it holds other operations, such as a configure or a test run"
        warnings.append(warning)
    else:
        found = store.pass_for(build)
        tree = store.tree(build.key)
        if found.configure is None:
            warnings.append(
                f"configure of {build.key} not recorded: reconfigure once; the run has no targets"
            )
        if tree is None:
            warnings.append(f"{build.key} has no {TREE}: the build tree and the tests are unknown")
    configure = found.configure if found is not None else None
    reply, written = _reply(configure, warnings)
    roots, source_dir, source_root = _roots(tree, written, repo_root)
    sessions: list[Session] = []
    commands: list[Command] = []
    for kind, operation in _operations(found):
        manifest = store.manifest(operation)
        session, read = _session(kind, operation, manifest, roots, warnings)
        sessions.append(session)
        commands.extend(read)
    targets = TargetGraph()
    if configure is not None and reply is not None and written is not None:
        targets = _targets(configure, reply, written, commands, roots, warnings)
    tests = _tests(store, found, tree, roots, warnings)
    for warning in (*capture_warnings(tuple(sessions)), *warnings):
        _LOG.warning("%s", warning)
    header = BuildHeader(
        build=build.name if build is not None else None,
        key=build.key if build is not None else None,
        tree=tree,
        source_dir=source_dir,
        source_root=source_root,
        labels=tuple(dict.fromkeys(label for s in sessions for label in s.labels)),
        tool_version=__version__,
    )
    return Run(
        header=header,
        roots=roots,
        sessions=tuple(sessions),
        targets=targets,
        commands=tuple(commands),
        tests=tests,
        warnings=tuple(warnings),
    )


def _operations(found: Pass | None) -> list[tuple[SessionKind, Operation]]:
    """The operations of the pass with their session kind, in pipeline order."""
    if found is None:
        return []
    chosen: list[tuple[SessionKind, Operation | None]] = [
        ("configure", found.configure),
        ("build", found.build),
        ("test", found.test),
        ("install", found.install),
    ]
    return [(kind, operation) for kind, operation in chosen if operation is not None]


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
    tree: Tree | None, written: tuple[str, str] | None, repo_root: Path | None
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
        build_dir=tree.build_dir if tree is not None else None,
        source_root=written_root,
        build_spellings=[written_build] if written_build is not None else (),
    )
    return roots, source_dir, source_root


def _session(
    kind: SessionKind,
    operation: Operation,
    manifest: Manifest,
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
    start = min(c.start_ms for c in commands)
    end = max(c.start_ms + c.duration_ms for c in commands)
    session = Session(
        kind=kind,
        operation=operation.id,
        start_ms=start,
        duration_ms=end - start,
        host=snippets.system_info_from_static(manifest.host) if manifest.host is not None else None,
        warnings=manifest.warnings,
        labels=manifest.labels,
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
    store: Store, found: Pass | None, tree: Tree | None, roots: PathRoots, warnings: list[str]
) -> tuple[TestDefinition, ...]:
    """The tests of the listing :func:`_listed_by` picks for the pass.

    A listing that cannot be read gives no tests and a warning.
    """
    if found is None or tree is None:
        return ()
    operation = _listed_by(store, found)
    if operation is None:
        return ()
    try:
        listing = load_object(operation.path / CTEST)
        return ctest.tests_from_listing(listing, roots, build_dir=tree.build_dir)
    except (FieldError, CMakeToolError) as exc:
        warnings.append(f"{operation.id}: tests not read: {exc}")
        return ()


def _listed_by(store: Store, found: Pass) -> Operation | None:
    """The operation whose ``ctest.json`` gives the tests, or ``None`` when the key has none.

    The build's own listing comes first, then that of the newest earlier build of the key,
    then the configure's. A plain ``ninja`` or ``make`` build arrives with a later hook and
    has no listing of its own, and the configure's lacks the command of every test whose
    program was not built yet (``docs/cmake-behaviors.md``, row 16).
    """
    build = found.build
    earlier = [
        op
        for op in store.operations(("build",))
        if op.key == build.key and op.started <= build.started and op != build
    ]
    for operation in (build, *reversed(earlier), found.configure):
        if operation is not None and (operation.path / CTEST).is_file():
            return operation
    return None
