"""The File API reply and the ``ctest`` listing, which share the ``backtraceGraph`` format."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from longpole.errors import FileApiError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.paths import PathRoots
from longpole.run import (
    Backtrace,
    EdgeKind,
    Frame,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
    TestDefinition,
)


@dataclass(frozen=True, kw_only=True)
class Reply:
    # Target files are relative to it.
    reply_dir: Path
    codemodel: Json
    # Both are absolute, spelled as CMake was given them.
    source_dir: str
    build_dir: str


def reply_dir(build_dir: Path) -> Path:
    return build_dir / ".cmake" / "api" / "v1" / "reply"


def read_reply(reply_dir: Path) -> Reply | None:
    indexes = sorted(reply_dir.glob("index-*.json")) if reply_dir.is_dir() else []
    if not indexes:
        return None
    try:
        entry = Fields(load_object(indexes[-1])).object("reply").optional_object("codemodel-v2")
        codemodel_file = entry.get("jsonFile") if entry is not None else None
        # An entry without jsonFile is CMake's report of an error.
        if not isinstance(codemodel_file, str):
            return None
        codemodel = load_object(reply_dir / codemodel_file)
        paths = Fields(codemodel).object("paths")
        return Reply(
            reply_dir=reply_dir,
            codemodel=codemodel,
            source_dir=paths.string("source"),
            build_dir=paths.string("build"),
        )
    except (FieldError, OSError) as exc:
        raise FileApiError(f"File API reply in {reply_dir}: {exc}") from exc


_EDGES: tuple[tuple[EdgeKind, str], ...] = (
    ("links", "linkLibraries"),
    ("links", "interfaceLinkLibraries"),
    ("orders", "orderDependencies"),
    ("compiles_with", "compileDependencies"),
    ("compiles_with", "interfaceCompileDependencies"),
    ("depends", "dependencies"),
)
"""Edge kind and the target-file array it comes from.

The ``interface*`` arrays exist only in the files of interface and imported
targets and say what a consumer of that target gets; they carry the same kind
as the array a real target uses for the same thing. ``dependencies`` is what
the generator makes a target wait for: the transitive closure of the others,
with an interface library looked through. It is the build order CMake itself
wrote down. ``objectDependencies`` (``$<TARGET_OBJECTS>``) is covered by
``orderDependencies``.
"""


def target_graph(
    reply: Reply,
    roots: PathRoots,
    *,
    labels: Mapping[str, tuple[str, ...]],
    configuration: str | None = None,
) -> tuple[TargetGraph, tuple[str, ...]]:
    """Interface and imported targets are nodes too, so that an edge never points at a missing node.

    The codemodel lists them apart as ``abstractTargets``.
    Paths in a target file are relative to the source directory, artifacts to
    the build directory. A multi-configuration generator describes every target
    once per configuration; ``configuration`` is read, or else the first one
    with a warning.
    """
    warnings: list[str] = []
    nodes: list[Target] = []
    edges: list[TargetEdge] = []
    try:
        configurations = Fields(reply.codemodel).objects("configurations")
        if not configurations:
            raise FieldError("codemodel has no configurations")
        wanted = (configuration or "").casefold()
        named = [
            c for c in configurations if (c.optional_string("name") or "").casefold() == wanted
        ]
        chosen = named[0] if named else configurations[0]
        if len(configurations) > 1 and not named:
            warnings.append(
                f"{len(configurations)} configurations in the codemodel; "
                f"read the first, {chosen.optional_string('name')!r}"
            )
        for entry in (*chosen.objects("targets"), *chosen.objects("abstractTargets")):
            target = Fields(load_object(reply.reply_dir / entry.string("jsonFile")))
            node, target_edges = _target(
                target, roots, source_dir=reply.source_dir, build_dir=reply.build_dir, labels=labels
            )
            nodes.append(node)
            edges.extend(target_edges)
    except (FieldError, OSError) as exc:
        raise FileApiError(f"File API codemodel in {reply.reply_dir}: {exc}") from exc
    return TargetGraph(nodes=tuple(nodes), edges=tuple(edges)), tuple(warnings)


def _target(
    target: Fields,
    roots: PathRoots,
    *,
    source_dir: str,
    build_dir: str,
    labels: Mapping[str, tuple[str, ...]],
) -> tuple[Target, tuple[TargetEdge, ...]]:
    target_id = target.string("id")
    name = target.string("name")
    graph = _read_graph(target)
    owner_name = f"target {name!r}"
    groups = target.objects("compileGroups")
    sources: list[Source] = []
    for item in target.objects("sources"):
        group = item.optional_int("compileGroupIndex")
        sources.append(
            Source(
                path=roots.rooted(item.string("path"), base=source_dir),
                generated=item.optional_bool("isGenerated") or False,
                language=groups[group].optional_string("language") if group is not None else None,
            )
        )

    node = Target(
        id=target_id,
        name=name,
        type=target.string("type"),
        imported=target.optional_bool("imported") or False,
        labels=labels.get(name, ()),
        defined_at=_backtrace(graph, target, roots, base=source_dir, owner_name=owner_name),
        artifacts=tuple(
            roots.rooted(item.string("path"), base=build_dir)
            for item in target.objects("artifacts")
        ),
        sources=tuple(sources),
    )
    edges: list[TargetEdge] = []
    for kind, key in _EDGES:
        for item in target.objects(key):
            edges.append(
                TargetEdge(
                    kind=kind,
                    target=target_id,
                    dependency=item.optional_string("id"),
                    fragment=item.optional_string("fragment"),
                    backtrace=_backtrace(
                        graph, item, roots, base=source_dir, owner_name=owner_name
                    ),
                )
            )
    return node, tuple(edges)


def tests_from_listing(
    doc: Json, roots: PathRoots, *, build_dir: str
) -> tuple[TestDefinition, ...]:
    """In the order ctest lists them. ``build_dir`` is the base for a relative working directory.

    A test with no ``command`` has no ``argv`` and no ``program``.
    """
    listing = Fields(doc)
    graph = _read_graph(listing)
    return tuple(_test(item, graph, roots, build_dir) for item in listing.objects("tests"))


def _test(
    item: Fields, graph: _BacktraceGraph | None, roots: PathRoots, build_dir: str
) -> TestDefinition:
    properties: dict[str, object] = {}
    for entry in item.objects("properties"):
        properties[entry.string("name")] = entry.value("value")
    command = item.value("command")
    argv = None if command is None else item.strings("command")
    working = properties.get("WORKING_DIRECTORY")
    return TestDefinition(
        name=item.string("name"),
        config=item.optional_string("config"),
        argv=argv,
        program=roots.rooted(argv[0]) if argv and argv[0].startswith("/") else None,
        working_dir=roots.rooted(working, base=build_dir) if isinstance(working, str) else None,
        defined_at=_backtrace(
            graph, item, roots, base=build_dir, owner_name=f"test {item.string('name')!r}"
        ),
        properties=properties,
    )


@dataclass(frozen=True, kw_only=True)
class _BacktraceGraph:
    """A ``backtraceGraph`` with its three arrays wrapped once, for many walks."""

    nodes: tuple[Fields, ...]
    files: tuple[str, ...]
    commands: tuple[str, ...]


def _read_graph(owner: Fields) -> _BacktraceGraph | None:
    trace = owner.optional_object("backtraceGraph")
    if trace is None:
        return None
    graph = Fields(trace)
    return _BacktraceGraph(
        nodes=graph.objects("nodes"),
        files=graph.strings("files"),
        commands=graph.strings("commands"),
    )


def _backtrace(
    graph: _BacktraceGraph | None, owner: Fields, roots: PathRoots, *, base: str, owner_name: str
) -> Backtrace:
    """The calls that made ``owner``, innermost first; a relative file name is under ``base``."""
    node = owner.optional_int("backtrace")
    if node is None:
        return ()
    if graph is None:
        raise FieldError(f"{owner_name} has a backtrace but no backtraceGraph")
    return _walk(graph, node, roots, base=base)


def _walk(graph: _BacktraceGraph, node: int, roots: PathRoots, *, base: str) -> Backtrace:
    nodes, files, commands = graph.nodes, graph.files, graph.commands
    frames: list[Frame] = []
    current: int | None = node
    while current is not None:
        entry = nodes[current]
        file = entry.integer("file")
        command = entry.optional_int("command")
        line = entry.optional_int("line")
        # The top-level file is a node of its own with no call in it; it says nothing
        # the frames below it do not.
        if line is not None or command is not None:
            frames.append(
                Frame(
                    file=roots.rooted(files[file], base=base),
                    line=line,
                    command=commands[command] if command is not None else None,
                )
            )
        current = entry.optional_int("parent")
    return tuple(frames)
