"""Turning stored captures into one run.

A run describes one pass over a build tree: a configure, a build, a test run
and an install, each as a session. This module picks which stored captures
make that pass. The pick is a pure function over capture summaries, so the
rules can be tested without a store on disk.

A capture takes part when its hook maps to a session kind (:data:`HOOK_KIND`).
Workflow and manual captures do not: the per-step hooks are always registered
with them, so a workflow index holds nothing the step captures lack.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from longpole.errors import UsageError
from longpole.run import SessionKind
from longpole.store import CaptureSummary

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
    tree. Captures whose ``core.cmake`` failed are skipped with a warning.
    An empty result is a selection with a warning, not an error.

    Raises:
        UsageError: Several trees and no ``explicit``; or an ``explicit`` capture
            has no session kind, has no usable files, shares its kind with
            another, or comes from another tree than the rest.
    """
    refs = sorted({s.capture_id: s for s in explicit}.values(), key=lambda s: s.capture_id)
    tree = _refs_tree(refs) if refs else _only_tree(summaries)
    if tree is None:
        return Selection(build_dir=None, captures=(), warnings=("no capture to assemble",))

    warnings: list[str] = []
    chosen: dict[SessionKind, CaptureSummary] = {_kind_of(ref): ref for ref in refs}
    candidates: dict[SessionKind, list[CaptureSummary]] = {}
    for summary in summaries:
        kind = HOOK_KIND.get(summary.hook)
        if kind is None or summary.build_dir != tree or kind in chosen:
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
        return Selection(build_dir=None, captures=(), warnings=tuple(warnings))
    for warning in warnings:
        _LOG.warning("%s", warning)
    return Selection(build_dir=tree, captures=ordered, warnings=tuple(warnings))


def _kind_of(ref: CaptureSummary) -> SessionKind:
    """Session kind of a capture named on the command line.

    Raises:
        UsageError: The hook has no kind, or ``core.cmake`` left nothing to read.
    """
    kind = HOOK_KIND.get(ref.hook)
    if kind is None:
        raise UsageError(
            f"capture {ref.capture_id} is a {ref.hook!r} capture; it has no session kind"
        )
    if ref.problem is not None:
        raise UsageError(f"capture {ref.capture_id} has no usable files: {ref.problem}")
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
