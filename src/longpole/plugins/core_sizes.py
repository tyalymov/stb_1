"""The ``core.sizes`` plugin: sizes of what the build produced, by kind, by target and by file.

CMake records the size of every output a command wrote, and ``core.files``
turned each output into a file node with an edge from the action that wrote
it. This plugin arranges those numbers so that a report can say what is large.
A file counts once, at the size the last command left it at, so a static
library that ``ar`` creates and ``ranlib`` rewrites is one artifact.

The kind of an artifact comes from the action that wrote it. A compile writes
an object, a custom command a generated file. A link writes what its target
is, as the File API says, and for a link with no target the file extension decides.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from longpole import __version__
from longpole.graphtypes import ActionNode, FileNode, TargetNode
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext

ID = "core.sizes"

SECTION_VERSION = 1
"""Format version of the section data, described in ``docs/report-format.md``."""

ArtifactKind = Literal["executable", "library", "object", "generated"]

KIND_ORDER: tuple[ArtifactKind, ...] = ("executable", "library", "object", "generated")
"""Display order of artifact kinds, the ones people ship first."""

_TARGET_TYPE_KINDS: dict[str, ArtifactKind] = {
    "EXECUTABLE": "executable",
    "SHARED_LIBRARY": "library",
    "STATIC_LIBRARY": "library",
    "MODULE_LIBRARY": "library",
}
_LIBRARY_SUFFIXES = frozenset({".a", ".lib", ".dylib", ".dll", ".so"})


@dataclass(frozen=True, kw_only=True)
class Artifact:
    """One output file with its size.

    Attributes:
        path: The file.
        size_bytes: Its size when the last command that wrote it finished.
        kind: What sort of artifact it is.
        target: Name of the target of the action that wrote it, if any.
    """

    path: RootedPath
    size_bytes: int
    kind: ArtifactKind
    target: str | None


@dataclass(frozen=True, kw_only=True)
class KindTotal:
    """Artifacts of one kind added up.

    Attributes:
        kind: The kind.
        count: How many artifacts.
        total_bytes: Their sizes added up.
    """

    kind: ArtifactKind
    count: int
    total_bytes: int


@dataclass(frozen=True, kw_only=True)
class TargetTotal:
    """Artifacts of one target added up, objects included.

    Attributes:
        target: Target name.
        count: How many artifacts.
        total_bytes: Their sizes added up.
    """

    target: str
    count: int
    total_bytes: int


@dataclass(frozen=True, kw_only=True)
class SizesData:
    """The data of the ``core.sizes`` section.

    Attributes:
        total_bytes: Every artifact added up, each counted once.
        by_kind: Totals per kind in :data:`KIND_ORDER`; only kinds present.
        by_target: Totals per target, largest first, at most ``--top``. A
            generator that belongs to no target is charged to none.
        largest: The biggest artifacts, largest first, at most ``--top``.
    """

    total_bytes: int
    by_kind: tuple[KindTotal, ...]
    by_target: tuple[TargetTotal, ...]
    largest: tuple[Artifact, ...]


class CoreSizes:
    """Plugin that writes the ``core.sizes`` section.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        reads: Data types the plugin reads.
        writes: Data types the plugin writes.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ("action", "file", "target", "belongs_to", "writes")
    writes: tuple[str, ...] = ("section:core.sizes",)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Collect the sized files that an action wrote and rank them."""
        artifacts = _artifacts(ctx)
        kind_counts: Counter[ArtifactKind] = Counter()
        kind_bytes: Counter[ArtifactKind] = Counter()
        target_counts: Counter[str] = Counter()
        target_bytes: Counter[str] = Counter()
        for artifact in artifacts:
            kind_counts[artifact.kind] += 1
            kind_bytes[artifact.kind] += artifact.size_bytes
            if artifact.target is not None:
                target_counts[artifact.target] += 1
                target_bytes[artifact.target] += artifact.size_bytes
        by_target = sorted(
            (
                TargetTotal(target=name, count=target_counts[name], total_bytes=target_bytes[name])
                for name in target_counts
            ),
            key=lambda total: (-total.total_bytes, total.target),
        )
        largest = sorted(artifacts, key=lambda a: (-a.size_bytes, a.path.root, a.path.path, a.kind))
        ctx.set_section(
            SizesData(
                total_bytes=sum(a.size_bytes for a in artifacts),
                by_kind=tuple(
                    KindTotal(kind=kind, count=kind_counts[kind], total_bytes=kind_bytes[kind])
                    for kind in KIND_ORDER
                    if kind in kind_counts
                ),
                by_target=tuple(by_target[: ctx.top]),
                largest=tuple(largest[: ctx.top]),
            ),
            version=SECTION_VERSION,
        )
        return ()


def _artifacts(ctx: AnalyzeContext) -> list[Artifact]:
    """One artifact per file node that has a size and a writer.

    A file with several writers goes to the one that wrote it last in graph order.
    """
    actions = {a.id: a for a in ctx.nodes("action") if isinstance(a, ActionNode)}
    targets = {t.id: t for t in ctx.nodes("target") if isinstance(t, TargetNode)}
    writers: dict[str, ActionNode] = {}
    for edge in ctx.edges("writes"):
        action = actions.get(edge.source)
        if action is not None:
            writers[edge.target] = action
    names = {t.id: t.name for t in ctx.run.targets.nodes}
    types = {t.id: t.type for t in ctx.run.targets.nodes}
    owners: dict[str, str] = {}
    for edge in ctx.edges("belongs_to"):
        target = targets.get(edge.target)
        if target is not None:
            owners.setdefault(edge.source, target.target)
    found: list[Artifact] = []
    for node in ctx.nodes("file"):
        writer = writers.get(node.id)
        if not isinstance(node, FileNode) or node.size is None or writer is None:
            continue
        owner = owners.get(writer.id)
        found.append(
            Artifact(
                path=node.path,
                size_bytes=node.size,
                kind=_kind(writer, node.path, types.get(owner) if owner else None),
                target=names.get(owner, owner) if owner else None,
            )
        )
    return found


def _kind(writer: ActionNode, path: RootedPath, target_type: str | None) -> ArtifactKind:
    """Classify an output by the action that wrote it."""
    if writer.kind == "compile":
        return "object"
    if writer.kind != "link":
        return "generated"
    if target_type is not None:
        return _TARGET_TYPE_KINDS.get(target_type, "library")
    if any(suffix in _LIBRARY_SUFFIXES for suffix in PurePosixPath(path.path).suffixes):
        return "library"
    return "executable"


PLUGIN = CoreSizes()
"""The core.sizes plugin."""
