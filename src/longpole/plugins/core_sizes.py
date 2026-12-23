"""The ``core.sizes`` plugin: sizes of what the build produced, by kind, by target and by file.

CMake records the size of every output a command wrote, and ``core.graph``
turned each output into a file node with a ``writes`` edge from the action that
wrote it. This plugin arranges those numbers so that a report can say what is
large. It reads the ``action``, ``file`` and ``target`` nodes and the
``belongs_to`` and ``writes`` edges, and writes only its section.

Example: the project of :mod:`longpole.plugins.core_graph` with a custom
command that generates ``version.h``. The parts that matter here:

    add_custom_command(OUTPUT version.h
      COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/version.h.in version.h
      DEPENDS version.h.in)
    add_library(util STATIC util.c)
    add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)

The link of ``util`` is four commands, and each one recorded ``libutil.a``
with its size at the end:

    build:2  cmake -E rm -f libutil.a      0 bytes
    build:3  ar qc libutil.a util.c.o    696 bytes
    build:4  ranlib libutil.a            696 bytes
    build:5  cmake -E touch libutil.a    696 bytes

Before the plugin, the graph holds a file node for each output, with the size
in bytes the last command left it at, and a ``writes`` edge from its action.
Each action drawn under a target has a ``belongs_to`` edge to it. For
``version.h`` that edge is matched by ``core.graph``, since the file is a source
of ``app``. ``@6890...`` is the File API id of the ``src`` directory,
shortened:

    target:app::@6890...    (File API type EXECUTABLE)
    |-- compile:app::@6890...:source:main.c  --writes-->  CMakeFiles/app.dir/main.c.o    576
    |-- link:app::@6890...                   --writes-->  app                          16880
    `-- custom:build:version.h               --writes-->  version.h                       18

    target:util::@6890...   (File API type STATIC_LIBRARY)
    |-- compile:util::@6890...:source:util.c --writes-->  CMakeFiles/util.dir/util.c.o   512
    `-- link:util::@6890...                  --writes-->  libutil.a                      696

The source files ``main.c``, ``util.c`` and ``CMakeLists.txt`` are file nodes
too, but no action wrote them and they have no size, so they are not
artifacts. After the plugin, the ``core.sizes`` section holds:

    total_bytes  18682

    by_kind      kind        count  total_bytes
                 executable      1        16880
                 library         1          696
                 object          2         1088
                 generated       1           18

    by_target    target  count  total_bytes
                 app         3        17474
                 util        2         1208

    largest      path                                size  kind        target
                 build/app                          16880  executable  app
                 build/libutil.a                      696  library     util
                 build/CMakeFiles/app.dir/main.c.o    576  object      app
                 build/CMakeFiles/util.dir/util.c.o   512  object      util
                 build/version.h                       18  generated   app

The rules behind it:

* A file counts once, at the size the last command left it at, so a static
  library that ``ar`` creates and ``ranlib`` rewrites is one artifact of 696
  bytes.
* Only a file that has a size and a writer is an artifact. A file with several
  writers goes to the one that wrote it last in graph order.
* The kind comes from the action that wrote the file. A compile writes an
  object, a custom command a generated file. A link writes what its target is,
  as the File API says. For a link with no target the file extension decides.
* An artifact is charged to the target of the action that wrote it, objects
  and generated files included. A generator that belongs to no target is
  charged to none.
* ``by_kind`` follows :data:`KIND_ORDER`. ``by_target`` and ``largest`` are
  largest first and hold at most ``--top`` rows each.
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
