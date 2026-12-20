"""Turning the operations of one pass over a build tree into one run.

A run describes one pass: a build, the configure of its key, and the test run
and install that followed it, each as a session (:meth:`longpole.store.Store.pass_for`).
:func:`select_pass` picks the pass. :func:`roots_for` then fixes the path roots
of the run, which every plugin shares, and :func:`assemble_run` runs the assemble
plugins over the operations and builds the :class:`~longpole.run.Run`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from longpole import __version__
from longpole.cmake import fileapi
from longpole.errors import FileApiError, UsageError
from longpole.model import PluginStatus, Tree, new_capture_id
from longpole.paths import PathRoots
from longpole.plugins import engine
from longpole.plugins.api import ASSEMBLE, AssembleContext, AssembleHook, CaptureInput, Plugin
from longpole.run import Run, RunDraft, RunHeader, SessionKind
from longpole.store import FILEAPI, Operation, Store

_LOG = logging.getLogger(__name__)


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


def select_pass(store: Store, build_ref: str) -> Selection:
    """Pick the pass of the build ``build_ref`` names (:meth:`Store.find_build`).

    ``latest`` in a store without a build gives a selection with a warning, not an
    error. A build whose configure was not recorded gives a pass without one and a
    warning.

    Raises:
        UnknownReferenceError: ``build_ref`` names no single build.
        SnippetFormatError: A snippet of a test run is not a JSON object.
    """
    build = store.find_build(build_ref)
    if build is None:
        warning = f"no build recorded in {store.root}"
        _LOG.warning("%s", warning)
        return Selection(build=None, tree=None, operations=(), warnings=(warning,))
    found = store.pass_for(build)
    warnings: tuple[str, ...] = ()
    if found.configure is None:
        warnings = (
            f"configure of {build.key} not recorded: reconfigure once; the run has no targets",
        )
        _LOG.warning("%s", warnings[0])
    chosen: list[tuple[SessionKind, Operation | None]] = [
        ("configure", found.configure),
        ("build", found.build),
        ("test", found.test),
        ("install", found.install),
    ]
    return Selection(
        build=build,
        tree=store.tree(build.key),
        operations=tuple((kind, op) for kind, op in chosen if op is not None),
        warnings=warnings,
    )


@dataclass(frozen=True, kw_only=True)
class RunRoots:
    """Where the paths of a run are rooted.

    Attributes:
        roots: What classifies a path as source, build or external.
        source_dir: The resolved top source directory, or ``None`` when unknown.
        source_root: The resolved directory ``source`` paths are relative to.
        warnings: What went wrong finding them, for the run to show.
    """

    roots: PathRoots
    source_dir: str | None
    source_root: str | None
    warnings: tuple[str, ...] = ()


def roots_for(selection: Selection, repo_root: Path | None) -> RunRoots:
    """Fix the path roots of a run before any plugin runs.

    The build root is the tree. The source directory is the top directory the
    configure's File API reply names; without a configure, or
    when its reply cannot be read, it is unknown and a warning says so (the
    plugin that reads the same reply fails on its own and is recorded). The
    source root, which ``source`` paths are relative to, is ``repo_root`` when
    given and the source directory otherwise. Both are returned resolved, with
    the spellings CMake used kept for matching.

    Raises:
        UsageError: ``repo_root`` does not contain the source directory.
    """
    written_source: str | None = None
    written_build: str | None = None
    warnings: list[str] = []
    for kind, operation in selection.operations:
        if kind == "configure":
            try:
                reply = fileapi.read_reply(operation.path / FILEAPI)
                if reply is not None:
                    written_source, written_build = fileapi.codemodel_paths(reply)
            except FileApiError as exc:
                warnings.append(f"source directory unknown: {exc}")
    source_dir = os.path.realpath(written_source) if written_source is not None else None
    if repo_root is None:
        source_root, written_root = source_dir, written_source
    else:
        source_root, written_root = os.path.realpath(repo_root), str(repo_root)
        if source_dir is not None and not _contains(source_root, source_dir):
            raise UsageError(
                f"--repo-root {repo_root} does not contain the source directory {source_dir}"
            )
    roots = PathRoots.of(
        build_dir=selection.build_dir,
        source_root=written_root,
        build_spellings=[written_build] if written_build is not None else (),
    )
    return RunRoots(
        roots=roots, source_dir=source_dir, source_root=source_root, warnings=tuple(warnings)
    )


def _contains(root: str, path: str) -> bool:
    """Whether ``path`` is ``root`` or lies under it."""
    return Path(path).is_relative_to(root)


def assemble_run(
    store: Store,
    selection: Selection,
    plugins: Sequence[Plugin],
    *,
    repo_root: Path | None,
    now: datetime,
) -> Run:
    """Run the assemble plugins over the operations of a pass and build the run.

    A plugin that fails is recorded in ``plugins`` and what it wrote is left
    out; the run is still made.

    Raises:
        UsageError: ``repo_root`` does not contain the source directory.
        StoreFormatError: A manifest of the pass is malformed.
    """
    found = roots_for(selection, repo_root)
    roots = found.roots
    run_id = new_capture_id(now)
    captures = tuple(
        CaptureInput(kind=kind, operation=operation, manifest=store.manifest(operation))
        for kind, operation in selection.operations
    )
    draft = RunDraft()

    def invoke(plugin: AssembleHook) -> tuple[str, ...]:
        context = AssembleContext(
            plugin_id=plugin.id,
            run_id=run_id,
            store_root=store.root,
            tree=selection.tree,
            captures=captures,
            roots=roots,
            _draft=draft,
        )
        return plugin.assemble(context)

    statuses: tuple[PluginStatus, ...] = engine.run_stage(ASSEMBLE, plugins, invoke)
    labels = dict.fromkeys(label for c in captures for label in c.manifest.labels)
    header = RunHeader(
        id=run_id,
        labels=tuple(labels),
        tool_version=__version__,
        build_dir=selection.build_dir,
        source_dir=found.source_dir,
        source_root=found.source_root,
        source_spellings=found.roots.source,
        build_spellings=found.roots.build,
    )
    return draft.finish(header, statuses, (*selection.warnings, *found.warnings))
