"""Turning stored captures into one run.

A run describes one pass over a build tree: a configure, a build, a test run
and an install, each as a session. This module picks which stored captures
make that pass. The pick is a pure function over capture summaries, so the
rules can be tested without a store on disk.

A capture takes part when its hook maps to a session kind (:data:`HOOK_KIND`).
Workflow and manual captures do not: the per-step hooks are always registered
with them, so a workflow index holds nothing the step captures lack.

:func:`select_captures` makes the pick. :func:`roots_for` then fixes the path
roots of the run, which every plugin shares, and :func:`assemble_run` runs the
assemble plugins over the picked captures and builds the :class:`~longpole.run.Run`.
"""

from __future__ import annotations

import itertools
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from longpole import __version__, dump
from longpole.cmake import fileapi
from longpole.errors import FileApiError, UsageError
from longpole.model import PluginStatus, new_capture_id
from longpole.paths import PathRoots
from longpole.plugins import engine
from longpole.plugins.api import ASSEMBLE, AssembleContext, AssembleHook, CaptureInput, Plugin
from longpole.run import Run, RunDraft, RunHeader, SessionKind
from longpole.store import CaptureSummary, Store

_LOG = logging.getLogger(__name__)

HOOK_KIND: Final[dict[str, SessionKind]] = {
    "postGenerate": "configure",
    "postCMakeBuild": "build",
    "postCTest": "test",
    "postCMakeInstall": "install",
}

# The order a pass happens in; a later kind captured before an earlier one is suspicious.
PIPELINE: Final[tuple[SessionKind, ...]] = ("configure", "build", "test", "install")


@dataclass(frozen=True, kw_only=True)
class Selection:
    """The captures that make one run.

    Attributes:
        build_dir: The build tree they share, or ``None`` when nothing was selected.
        captures: Chosen captures with their session kind, in pipeline order,
            at most one per kind.
        warnings: Things the reader of the run should know, in the order found.
    """

    build_dir: str | None
    captures: tuple[tuple[SessionKind, CaptureSummary], ...]
    warnings: tuple[str, ...]


def select_captures(
    summaries: Sequence[CaptureSummary], explicit: Sequence[CaptureSummary]
) -> Selection:
    """Pick the captures of one pass over one build tree.

    Without ``explicit`` the tree is the only one the store has, and each kind
    takes its newest capture. With ``explicit`` the tree is the one they name,
    they win for their kinds, and the other kinds are filled from the same
    tree. Captures with no usable files are skipped with a warning, and a
    ``ctest -N`` capture, which ran no test, is skipped quietly.
    An empty result is a selection with a warning, not an error.

    Raises:
        UsageError: Several trees and no ``explicit``; or an ``explicit`` capture
            has no session kind, has no usable files, is a ``ctest -N`` listing,
            shares its kind with another, or comes from another tree than the rest.
    """
    refs = sorted({s.capture_id: s for s in explicit}.values(), key=lambda s: s.capture_id)
    tree = _refs_tree(refs) if refs else _only_tree(summaries)
    if tree is None:
        _LOG.warning("no capture to assemble")
        return Selection(build_dir=None, captures=(), warnings=("no capture to assemble",))

    warnings: list[str] = []
    chosen: dict[SessionKind, CaptureSummary] = {_kind_of(ref): ref for ref in refs}
    candidates: dict[SessionKind, list[CaptureSummary]] = {}
    for summary in summaries:
        kind = HOOK_KIND.get(summary.hook)
        if kind is None or summary.build_dir != tree or kind in chosen:
            continue
        if summary.show_only:
            _LOG.debug("skipped capture %s: ctest only listed the tests", summary.capture_id)
            continue
        if summary.problem is not None:
            warnings.append(f"skipped capture {summary.capture_id}: {summary.problem}")
            continue
        candidates.setdefault(kind, []).append(summary)

    for kind, found in candidates.items():
        newest = max(found, key=lambda s: s.capture_id)
        chosen[kind] = newest
        if len(found) > 1:
            warnings.append(
                f"{len(found)} {kind} captures of {tree}; took the newest, {newest.capture_id}"
            )

    ordered: tuple[tuple[SessionKind, CaptureSummary], ...] = tuple(
        (kind, chosen[kind]) for kind in PIPELINE if kind in chosen
    )
    warnings.extend(_order_warnings(ordered))
    if "configure" not in chosen:
        warnings.append("no configure capture: the run has no targets")
    if not ordered:
        warnings.append("no capture to assemble")
    for warning in warnings:
        _LOG.warning("%s", warning)
    if not ordered:
        return Selection(build_dir=None, captures=(), warnings=tuple(warnings))
    return Selection(build_dir=tree, captures=ordered, warnings=tuple(warnings))


def _kind_of(ref: CaptureSummary) -> SessionKind:
    """Session kind of a capture named on the command line.

    Raises:
        UsageError: The hook has no kind, nothing is readable in the capture, or it
            only listed tests with ``ctest -N``.
    """
    kind = HOOK_KIND.get(ref.hook)
    if kind is None:
        raise UsageError(
            f"capture {ref.capture_id} is a {ref.hook!r} capture; it has no session kind"
        )
    if ref.problem is not None:
        raise UsageError(f"capture {ref.capture_id} has no usable files: {ref.problem}")
    if ref.show_only:
        raise UsageError(f"capture {ref.capture_id} is a ctest -N listing; no test ran in it")
    return kind


def _refs_tree(refs: Sequence[CaptureSummary]) -> str:
    """The one tree the named captures share, after checking each is usable.

    Raises:
        UsageError: A capture is unusable, two share a kind, or they span trees.
    """
    seen: dict[SessionKind, CaptureSummary] = {}
    for ref in refs:
        kind = _kind_of(ref)
        if kind in seen:
            raise UsageError(
                f"captures {seen[kind].capture_id} and {ref.capture_id} are both {kind} captures"
            )
        seen[kind] = ref
    trees = sorted({ref.build_dir for ref in refs})
    if len(trees) > 1:
        raise UsageError("captures come from different build trees: " + ", ".join(trees))
    return trees[0]


def _only_tree(summaries: Sequence[CaptureSummary]) -> str | None:
    """The build tree of the captures that have a session kind, or ``None`` if there are none.

    Raises:
        UsageError: They come from several trees.
    """
    trees = sorted({s.build_dir for s in summaries if s.hook in HOOK_KIND})
    if len(trees) > 1:
        raise UsageError(
            "the store holds captures of several build trees: "
            + ", ".join(trees)
            + "; name the captures with --capture"
        )
    return trees[0] if trees else None


def _order_warnings(ordered: Sequence[tuple[SessionKind, CaptureSummary]]) -> list[str]:
    """Warn where a later step was captured before the step it follows."""
    warnings: list[str] = []
    for (before_kind, before), (after_kind, after) in itertools.pairwise(ordered):
        if after.capture_id < before.capture_id:
            warnings.append(
                f"{after_kind} capture {after.capture_id} is older than "
                f"{before_kind} capture {before.capture_id}"
            )
    return warnings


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


def roots_for(store: Store, selection: Selection, repo_root: Path | None) -> RunRoots:
    """Fix the path roots of a run before any plugin runs.

    The build root is the tree. The source directory is the top directory the
    selected configure capture's File API reply names; without that capture, or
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
    for kind, summary in selection.captures:
        if kind == "configure":
            try:
                reply = fileapi.read_reply(dump.reply_dir(store.captures_dir / summary.capture_id))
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
    """Run the assemble plugins over the selected captures and build the run.

    A plugin that fails is recorded in ``plugins`` and what it wrote is left
    out; the run is still made.

    Raises:
        UsageError: ``repo_root`` does not contain the source directory.
        DumpFormatError: A selected capture's manifest is malformed.
    """
    found = roots_for(store, selection, repo_root)
    roots = found.roots
    run_id = new_capture_id(now)
    manifests = {
        summary.capture_id: dump.read_manifest(store.captures_dir / summary.capture_id)
        for _, summary in selection.captures
    }
    draft = RunDraft()

    def invoke(plugin: AssembleHook) -> tuple[str, ...]:
        captures = tuple(
            CaptureInput(
                kind=kind,
                capture_id=summary.capture_id,
                manifest=manifests[summary.capture_id],
                raw_dir=store.captures_dir / summary.capture_id / "raw" / plugin.id,
            )
            for kind, summary in selection.captures
        )
        context = AssembleContext(
            plugin_id=plugin.id,
            run_id=run_id,
            store_root=store.root,
            captures=captures,
            roots=roots,
            _draft=draft,
        )
        return plugin.assemble(context)

    statuses: tuple[PluginStatus, ...] = engine.run_stage(ASSEMBLE, plugins, invoke)
    labels = dict.fromkeys(label for m in manifests.values() for label in m.labels)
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
