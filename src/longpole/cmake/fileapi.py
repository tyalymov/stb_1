"""Read the target dependency graph and toolchains through CMake's File API.

Instrumentation snippets say how long each step took but not what depended
on what; the File API does. A client drops a query file into
``<build>/.cmake/api/v1/query/<client>/`` and CMake answers at generate time
under ``.cmake/api/v1/reply/``. longpole asks for ``codemodel`` version 2
(targets, their dependencies, sources and artifacts) and ``toolchains``
version 1 (which compiler serves which language).

The reply exists only for a tree generated after the query was written. A
missing reply is a normal state, reported as ``None``, so that the caller can
plant the query for the next configure and carry on without a graph.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from longpole.errors import FileApiError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import Graph, TargetNode, Toolchain
from longpole.paths import PathRoots
from longpole.run import Backtrace, EdgeKind, Frame, Source, Target, TargetEdge, TargetGraph

CLIENT = "client-longpole"
"""Our client directory name under ``.cmake/api/v1/query/``."""

QUERY: Json = {
    "requests": [
        {"kind": "codemodel", "version": 2},
        {"kind": "toolchains", "version": 1},
    ]
}
"""Shared stateful query: codemodel for the graph, toolchains for the compilers."""


@dataclass(frozen=True, kw_only=True)
class Reply:
    """The parts of a File API reply longpole reads.

    Attributes:
        reply_dir: ``<build>/.cmake/api/v1/reply``; target files are relative to it.
        codemodel: The ``codemodel`` version 2 object.
        toolchains: The ``toolchains`` version 1 object, or ``None`` when CMake
            did not answer that request.
    """

    reply_dir: Path
    codemodel: Json
    toolchains: Json | None


def query_path(build_dir: Path) -> Path:
    """Where our query file lives in a build tree."""
    return build_dir / ".cmake" / "api" / "v1" / "query" / CLIENT / "query.json"


def write_query(build_dir: Path) -> Path:
    """Ask CMake for the codemodel and toolchains on its next generate.

    Creates the query directory if needed and writes the same content every
    time, so calling it twice is harmless. The build tree need not exist yet:
    a query placed before the first configure is answered by that configure.
    """
    path = query_path(build_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(QUERY, indent=2) + "\n", encoding="utf-8")
    return path


def reply_dir(build_dir: Path) -> Path:
    """Where CMake answers File API queries in a build tree."""
    return build_dir / ".cmake" / "api" / "v1" / "reply"


def read_reply(reply_dir: Path) -> Reply | None:
    """Load the newest reply to our query from a reply directory, if CMake answered it.

    The directory is either the tree's own (:func:`reply_dir`) or a copy of
    it, as a capture keeps.

    Raises:
        FileApiError: A reply file exists but is not the JSON the File API
            promises.
    """
    indexes = sorted(reply_dir.glob("index-*.json")) if reply_dir.is_dir() else []
    if not indexes:
        return None
    try:
        reply = Fields(load_object(indexes[-1])).object("reply")
        files = _client_files(reply)
        if "codemodel" not in files:
            files = _shared_files(reply)
        if "codemodel" not in files:
            return None
        toolchains = files.get("toolchains")
        return Reply(
            reply_dir=reply_dir,
            codemodel=load_object(reply_dir / files["codemodel"]),
            toolchains=load_object(reply_dir / toolchains) if toolchains else None,
        )
    except FieldError as exc:
        raise FileApiError(f"File API reply in {reply_dir}: {exc}") from exc


def _client_files(reply: Fields) -> dict[str, str]:
    """Reply files of the stateful query in ``client-longpole``, by object kind."""
    responses = reply.optional_object(CLIENT)
    if responses is None:
        return {}
    answers = Fields(responses).object("query.json").objects("responses")
    return {answer.string("kind"): answer.string("jsonFile") for answer in answers}


def _shared_files(reply: Fields) -> dict[str, str]:
    """Reply files of the shared stateless query, as ``cmake_file_api(QUERY ...)`` asks it.

    CMake lists those at the top of ``reply`` as ``codemodel-v2`` and
    ``toolchains-v1``. An entry without ``jsonFile`` is an error report and is skipped.
    """
    files: dict[str, str] = {}
    for key, kind in (("codemodel-v2", "codemodel"), ("toolchains-v1", "toolchains")):
        entry = reply.optional_object(key)
        if entry is not None and isinstance(entry.get("jsonFile"), str):
            files[kind] = Fields(entry).string("jsonFile")
    return files


def graph_from_reply(reply: Reply, *, configuration: str | None = None) -> Graph:
    """Build the target graph from a codemodel reply.

    Single-configuration generators have exactly one configuration; for a
    multi-configuration generator the first is used unless one is named.
    Edges follow the codemodel's ``dependencies``, which list what the
    generator makes a target wait for, transitive link dependencies included.

    Raises:
        FileApiError: The codemodel or a target file lacks a promised field,
            or the named configuration does not exist.
    """
    try:
        configurations = Fields(reply.codemodel).objects("configurations")
        chosen = _configuration(configurations, configuration)
        targets: list[TargetNode] = []
        edges: list[tuple[str, str]] = []
        for entry in chosen.objects("targets"):
            target = Fields(load_object(reply.reply_dir / entry.string("jsonFile")))
            target_id = target.string("id")
            targets.append(
                TargetNode(
                    id=target_id,
                    name=target.string("name"),
                    type=target.string("type"),
                    artifacts=tuple(a.string("path") for a in target.objects("artifacts")),
                    sources=tuple(s.string("path") for s in target.objects("sources")),
                )
            )
            edges.extend((target_id, dep.string("id")) for dep in target.objects("dependencies"))
    except FieldError as exc:
        raise FileApiError(f"File API codemodel in {reply.reply_dir}: {exc}") from exc
    return Graph(source="file-api", targets=tuple(targets), edges=tuple(edges))


def codemodel_paths(reply: Reply) -> tuple[str, str]:
    """The top source directory and the build directory the codemodel was made for.

    Both are absolute, spelled as CMake was given them.

    Raises:
        FileApiError: The codemodel has no ``paths`` object with both.
    """
    try:
        paths = Fields(reply.codemodel).object("paths")
        return paths.string("source"), paths.string("build")
    except FieldError as exc:
        raise FileApiError(f"File API codemodel in {reply.reply_dir}: {exc}") from exc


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
    source_dir: str,
    build_dir: str,
    labels: Mapping[str, tuple[str, ...]],
) -> tuple[TargetGraph, tuple[str, ...]]:
    """Build the run's target graph from a codemodel reply.

    Nodes carry where the target was defined, its artifacts and sources, and
    the ``LABELS`` the caller found by target name. Interface and imported
    targets, which the codemodel lists apart as ``abstractTargets``, are nodes
    too, so that an edge never points at a missing node. Edges come from the
    dependencies CMake records with their call (``target_link_libraries``,
    ``add_dependencies``, compile-time use) and from ``dependencies``, the
    generator's own build order. A link item that is not a target (``-lm``) is
    an edge with a ``fragment`` and no dependency.

    Paths in a target file are relative to ``source_dir``, artifacts to
    ``build_dir``. A multi-configuration generator describes every target once
    per configuration; the first configuration is used, and the warning says so.

    Returns:
        The graph and the warnings raised while reading it.

    Raises:
        FileApiError: The codemodel or a target file lacks a promised field.
    """
    warnings: list[str] = []
    nodes: list[Target] = []
    edges: list[TargetEdge] = []
    try:
        configurations = Fields(reply.codemodel).objects("configurations")
        chosen = _configuration(configurations, None)
        if len(configurations) > 1:
            warnings.append(
                f"{len(configurations)} configurations in the codemodel; "
                f"read the first, {chosen.optional_string('name')!r}"
            )
        for entry in (*chosen.objects("targets"), *chosen.objects("abstractTargets")):
            target = Fields(load_object(reply.reply_dir / entry.string("jsonFile")))
            node, target_edges = _target(
                target, roots, source_dir=source_dir, build_dir=build_dir, labels=labels
            )
            nodes.append(node)
            edges.extend(target_edges)
    except FieldError as exc:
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
    """One target file as a node and the edges that leave it.

    Raises:
        FieldError: A field is missing or has the wrong type.
    """
    target_id = target.string("id")
    name = target.string("name")
    trace = target.optional_object("backtraceGraph")
    graph = _read_graph(Fields(trace)) if trace is not None else None

    def trace_of(owner: Fields) -> Backtrace:
        index = owner.optional_int("backtrace")
        if index is None:
            return ()
        if graph is None:
            raise FieldError(f"target {name!r} has a backtrace but no backtraceGraph")
        return _walk(graph, index, roots, base=source_dir)

    groups = target.objects("compileGroups")
    sources: list[Source] = []
    for item in target.objects("sources"):
        group = item.optional_int("compileGroupIndex")
        if group is not None and not 0 <= group < len(groups):
            raise FieldError(f"source {item.string('path')!r} names compile group {group}")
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
        defined_at=trace_of(target),
        artifacts=tuple(
            roots.rooted(item.string("path"), base=build_dir)
            for item in target.objects("artifacts")
        ),
        sources=tuple(sources),
    )
    edges: list[TargetEdge] = []
    for kind, key in _EDGES:
        for item in target.objects(key):
            dependency = item.optional_string("id")
            fragment = item.optional_string("fragment")
            if dependency is None and fragment is None:
                raise FieldError(f"an entry of {key!r} in {name!r} has neither id nor fragment")
            edges.append(
                TargetEdge(
                    kind=kind,
                    target=target_id,
                    dependency=dependency,
                    fragment=fragment,
                    backtrace=trace_of(item),
                )
            )
    return node, tuple(edges)


@dataclass(frozen=True, kw_only=True)
class _BacktraceGraph:
    """A ``backtraceGraph`` with its three arrays wrapped once, for many walks."""

    nodes: tuple[Fields, ...]
    files: tuple[str, ...]
    commands: tuple[str, ...]


def _read_graph(graph: Fields) -> _BacktraceGraph:
    """Wrap the arrays of a ``backtraceGraph``.

    Raises:
        FieldError: An array is missing or has the wrong type.
    """
    return _BacktraceGraph(
        nodes=graph.objects("nodes"),
        files=graph.strings("files"),
        commands=graph.strings("commands"),
    )


def backtrace(graph: Fields, node: int | None, roots: PathRoots, *, base: str) -> Backtrace:
    """Walk a File API ``backtraceGraph`` from one node to the top, innermost call first.

    ``graph`` is the ``backtraceGraph`` object of a target file or of the
    ``ctest`` listing. The top-level file, which CMake records as a node with
    neither ``command`` nor ``line``, is left out. File paths relative to
    ``base`` (the top source dir) are rooted against it.

    Raises:
        FieldError: The graph lacks a field, an index points outside it, or the
            parents form a loop.
    """
    if node is None:
        return ()
    return _walk(_read_graph(graph), node, roots, base=base)


def _walk(graph: _BacktraceGraph, node: int | None, roots: PathRoots, *, base: str) -> Backtrace:
    """The walk of :func:`backtrace` over a graph that is already wrapped.

    Raises:
        FieldError: An index points outside the graph, or the parents form a loop.
    """
    if node is None:
        return ()
    nodes, files, commands = graph.nodes, graph.files, graph.commands
    frames: list[Frame] = []
    current: int | None = node
    for _ in range(len(nodes) + 1):
        if current is None:
            return tuple(frames)
        if not 0 <= current < len(nodes):
            raise FieldError(f"backtrace node {current} is outside the graph")
        entry = nodes[current]
        file = entry.integer("file")
        command = entry.optional_int("command")
        line = entry.optional_int("line")
        if not 0 <= file < len(files) or (command is not None and not 0 <= command < len(commands)):
            raise FieldError(f"backtrace node {current} names a file or command that is not listed")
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
    raise FieldError("backtrace graph has a parent loop")


def toolchains_from_reply(reply: Reply) -> tuple[Toolchain, ...]:
    """Read which compiler CMake chose for each language.

    Raises:
        FileApiError: The toolchains object lacks a promised field.
    """
    if reply.toolchains is None:
        return ()
    try:
        toolchains: list[Toolchain] = []
        for entry in Fields(reply.toolchains).objects("toolchains"):
            compiler = entry.optional_object("compiler")
            about = Fields(compiler) if compiler is not None else Fields({})
            toolchains.append(
                Toolchain(
                    language=entry.string("language"),
                    compiler_id=about.optional_string("id"),
                    compiler_path=about.optional_string("path"),
                    compiler_version=about.optional_string("version"),
                )
            )
    except FieldError as exc:
        raise FileApiError(f"File API toolchains in {reply.reply_dir}: {exc}") from exc
    return tuple(toolchains)


def _configuration(configurations: tuple[Fields, ...], name: str | None) -> Fields:
    """Pick the configuration to read.

    Raises:
        FieldError: There are no configurations, or none has the wanted name.
    """
    if not configurations:
        raise FieldError("codemodel has no configurations")
    if name is None:
        return configurations[0]
    for configuration in configurations:
        if configuration.optional_string("name") == name:
            return configuration
    raise FieldError(f"codemodel has no configuration named {name!r}")
