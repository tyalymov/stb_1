"""The File API gives us the target graph and the compilers, or tells us it has not answered yet."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cmake.fileapi import (
    CLIENT,
    backtrace,
    codemodel_paths,
    graph_from_reply,
    query_path,
    read_reply,
    reply_dir,
    target_graph,
    toolchains_from_reply,
    write_query,
)
from longpole.errors import FileApiError
from longpole.jsonfields import FieldError, Fields, Json
from longpole.paths import PathRoots, RootedPath
from longpole.run import Frame
from tests.conftest import BuiltChain, make_project
from tests.support.cmake import CMakeProject, InstrumentationQuery


def test_write_query_is_idempotent_and_asks_for_codemodel_and_toolchains(tmp_path: Path) -> None:
    """The query file lands under our client directory and rewriting it changes nothing."""
    first = write_query(tmp_path / "build")
    second = write_query(tmp_path / "build")
    assert first == second == query_path(tmp_path / "build")
    requests = json.loads(first.read_text(encoding="utf-8"))["requests"]
    assert {(r["kind"], r["version"]) for r in requests} == {("codemodel", 2), ("toolchains", 1)}


def test_no_reply_directory_means_no_reply(tmp_path: Path) -> None:
    """A tree that was never generated with our query has nothing to read."""
    assert read_reply(reply_dir(tmp_path)) is None


BACKTRACE_GRAPH: Json = {
    "files": ["CMakeLists.txt", "cmake/helpers.cmake"],
    "commands": ["add_library", "make_lib", "add_executable", "target_link_libraries", "include"],
    "nodes": [
        {"file": 0},
        {"file": 0, "line": 20, "command": 4, "parent": 0},
        {"file": 1, "line": 3, "command": 1, "parent": 1},
        {"file": 1, "line": 4, "command": 0, "parent": 2},
        {"file": 0, "line": 30, "command": 2, "parent": 0},
        {"file": 0, "line": 31, "command": 3, "parent": 0},
    ],
}
"""``lib`` is made by ``make_lib`` (node 2) from an included file; ``app`` is plain."""


def _write_reply(
    build_dir: Path, *, with_client: bool = True, configurations: tuple[str, ...] = ("",)
) -> Path:
    """Write a hand-made File API reply with two targets, ``app`` depending on ``lib``.

    ``app`` links ``lib`` and ``-lm`` (a call-site backtrace each), is ordered after
    ``lib`` with no call recorded, and has one generated and one plain source.
    """
    reply = build_dir / ".cmake" / "api" / "v1" / "reply"
    reply.mkdir(parents=True)
    lib: Json = {
        "id": "lib::@1",
        "name": "lib",
        "type": "STATIC_LIBRARY",
        "artifacts": [{"path": "liblib.a"}],
        "sources": [{"path": "lib.c", "compileGroupIndex": 0}],
        "compileGroups": [{"language": "CXX"}],
        "backtrace": 3,
        "backtraceGraph": BACKTRACE_GRAPH,
        "dependencies": [],
    }
    app: Json = {
        "id": "app::@1",
        "name": "app",
        "type": "EXECUTABLE",
        "artifacts": [{"path": "app"}],
        "sources": [
            {"path": "main.c"},
            {"path": "/build/gen.c", "isGenerated": True, "compileGroupIndex": 0},
        ],
        "compileGroups": [{"language": "C"}],
        "backtrace": 4,
        "backtraceGraph": BACKTRACE_GRAPH,
        "dependencies": [{"id": "lib::@1"}],
        "linkLibraries": [
            {"id": "lib::@1", "backtrace": 5},
            {"fragment": "-lm", "backtrace": 5},
        ],
        "orderDependencies": [{"id": "lib::@1"}],
        "compileDependencies": [{"id": "lib::@1", "backtrace": 5}],
        "objectDependencies": [{"id": "lib::@1", "backtrace": 5}],
    }
    codemodel: Json = {
        "kind": "codemodel",
        "paths": {"source": "/src", "build": "/build"},
        "configurations": [
            {
                "name": name,
                "targets": [
                    {"id": "lib::@1", "name": "lib", "jsonFile": "target-lib.json"},
                    {"id": "app::@1", "name": "app", "jsonFile": "target-app.json"},
                ],
            }
            for name in configurations
        ],
    }
    toolchains: Json = {
        "kind": "toolchains",
        "toolchains": [
            {"language": "C", "compiler": {"id": "GNU", "path": "/usr/bin/cc", "version": "14.2"}}
        ],
    }
    answers: Json = {
        "query.json": {
            "responses": [
                {"kind": "codemodel", "jsonFile": "codemodel-v2.json"},
                {"kind": "toolchains", "jsonFile": "toolchains-v1.json"},
            ]
        }
    }
    index: Json = {"reply": {CLIENT: answers} if with_client else {}}
    for name, document in [
        ("target-lib.json", lib),
        ("target-app.json", app),
        ("codemodel-v2.json", codemodel),
        ("toolchains-v1.json", toolchains),
        ("index-2026-10-31T00-00-00-0000.json", index),
    ]:
        (reply / name).write_text(json.dumps(document), encoding="utf-8")
    return reply


def test_graph_and_toolchains_from_a_reply(tmp_path: Path) -> None:
    """Targets, edges and compilers come out of the reply files as the model expects."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None

    graph = graph_from_reply(reply)
    assert graph.source == "file-api"
    assert [t.name for t in graph.targets] == ["lib", "app"]
    assert graph.target("app::@1").artifacts == ("app",)
    assert graph.target("lib::@1").sources == ("lib.c",)
    assert graph.edges == (("app::@1", "lib::@1"),)
    assert graph.dependencies_of("app::@1") == ("lib::@1",)

    (toolchain,) = toolchains_from_reply(reply)
    assert toolchain.language == "C"
    assert toolchain.compiler_id == "GNU"
    assert toolchain.compiler_path == "/usr/bin/cc"
    assert toolchain.compiler_version == "14.2"


def _roots() -> PathRoots:
    """The roots of the synthetic reply."""
    return PathRoots.of(build_dir="/build", source_root="/src")


def test_reply_for_another_client_only_is_no_reply(tmp_path: Path) -> None:
    """An index that does not mention our client means CMake never saw our query."""
    _write_reply(tmp_path, with_client=False)
    assert read_reply(reply_dir(tmp_path)) is None


def test_unknown_configuration_is_an_error(tmp_path: Path) -> None:
    """Asking for a configuration the codemodel does not have fails by name."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    with pytest.raises(FileApiError, match="Release"):
        graph_from_reply(reply, configuration="Release")


def test_broken_reply_file_is_a_file_api_error(tmp_path: Path) -> None:
    """A target file that is not JSON is reported as a File API problem, with the location."""
    reply = _write_reply(tmp_path)
    (reply / "target-app.json").write_text("{not json", encoding="utf-8")
    loaded = read_reply(reply_dir(tmp_path))
    assert loaded is not None
    with pytest.raises(FileApiError, match="codemodel"):
        graph_from_reply(loaded)


def _src(path: str) -> RootedPath:
    return RootedPath(root="source", path=path)


def test_the_codemodel_names_its_source_and_build_dirs(tmp_path: Path) -> None:
    """Both come as CMake spelled them, source first."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    assert codemodel_paths(reply) == ("/src", "/build")


def test_targets_come_with_paths_languages_labels_and_where_they_were_defined(
    tmp_path: Path,
) -> None:
    """Sources are rooted against the source dir and take the language of their compile group."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, warnings = target_graph(
        reply, _roots(), source_dir="/src", build_dir="/build", labels={"app": ("ui",)}
    )
    assert warnings == ()
    lib, app = graph.nodes
    assert (app.id, app.name, app.type, app.labels) == ("app::@1", "app", "EXECUTABLE", ("ui",))
    assert lib.labels == ()
    assert app.artifacts == (RootedPath(root="build", path="app"),)
    plain, generated = app.sources
    assert (plain.path, plain.generated, plain.language) == (_src("main.c"), False, None)
    assert generated.path == RootedPath(root="build", path="gen.c")
    assert (generated.generated, generated.language) == (True, "C")
    assert lib.sources[0].language == "CXX"


def test_a_link_fragment_becomes_an_edge_without_a_dependency(tmp_path: Path) -> None:
    """``-lm`` is no target, so the edge carries the fragment; the four kinds are kept apart."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, _ = target_graph(reply, _roots(), source_dir="/src", build_dir="/build", labels={})
    summary = [(e.kind, e.target, e.dependency, e.fragment) for e in graph.edges]
    assert summary == [
        ("links", "app::@1", "lib::@1", None),
        ("links", "app::@1", None, "-lm"),
        ("orders", "app::@1", "lib::@1", None),
        ("compiles_with", "app::@1", "lib::@1", None),
        ("depends", "app::@1", "lib::@1", None),
    ]
    links, _, orders, _, _ = graph.edges
    assert [frame.line for frame in links.backtrace] == [31]
    assert orders.backtrace == ()


def test_a_backtrace_runs_from_the_innermost_call_to_the_top_file(tmp_path: Path) -> None:
    """``make_lib`` called from an included file: the add_library line comes first, no top file."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, _ = target_graph(reply, _roots(), source_dir="/src", build_dir="/build", labels={})
    lib, app = graph.nodes
    helpers = _src("cmake/helpers.cmake")
    assert lib.defined_at == (
        Frame(file=helpers, line=4, command="add_library"),
        Frame(file=helpers, line=3, command="make_lib"),
        Frame(file=_src("CMakeLists.txt"), line=20, command="include"),
    )
    assert app.defined_at[0] == Frame(
        file=_src("CMakeLists.txt"), line=30, command="add_executable"
    )


def test_a_multi_config_codemodel_reads_the_first_configuration_and_says_so(
    tmp_path: Path,
) -> None:
    """Targets would repeat per configuration; one copy is kept."""
    _write_reply(tmp_path, configurations=("Debug", "Release"))
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, warnings = target_graph(
        reply, _roots(), source_dir="/src", build_dir="/build", labels={}
    )
    assert [node.name for node in graph.nodes] == ["lib", "app"]
    assert len(warnings) == 1
    assert "2 configurations" in warnings[0]
    assert "'Debug'" in warnings[0]


def test_a_dependency_with_neither_id_nor_fragment_is_a_file_api_error(tmp_path: Path) -> None:
    """The reply is malformed; the message names the target."""
    reply_files = _write_reply(tmp_path)
    app = json.loads((reply_files / "target-app.json").read_text(encoding="utf-8"))
    app["linkLibraries"] = [{"backtrace": 5}]
    (reply_files / "target-app.json").write_text(json.dumps(app), encoding="utf-8")
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    with pytest.raises(FileApiError, match="neither id nor fragment"):
        target_graph(reply, _roots(), source_dir="/src", build_dir="/build", labels={})


@pytest.mark.parametrize(
    "node",
    [
        pytest.param({"file": 0, "parent": 7}, id="parent-outside"),
        pytest.param({"file": 3}, id="file-outside"),
        pytest.param({"file": 0, "command": 9}, id="command-outside"),
        pytest.param({"file": 0, "parent": 0}, id="loop"),
    ],
)
def test_a_backtrace_that_does_not_fit_its_graph_is_a_field_error(node: Json) -> None:
    """An index outside the arrays, or a parent loop, is reported instead of followed."""
    graph = Fields({"files": ["CMakeLists.txt"], "commands": ["add_library"], "nodes": [node]})
    with pytest.raises(FieldError):
        backtrace(graph, 0, _roots(), base="/src")


def test_no_backtrace_node_is_no_frames() -> None:
    """A target without a recorded call has an empty backtrace."""
    assert backtrace(Fields({}), None, _roots(), base="/src") == ()


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_run_graph_has_edges_definitions_and_generated_sources(
    built_chain: BuiltChain,
) -> None:
    """On a real CMake: b links a, c links b, with the CMakeLists lines of the chain fixture."""
    reply = read_reply(reply_dir(built_chain.project.build_dir))
    assert reply is not None
    source_dir, build_dir = codemodel_paths(reply)
    roots = PathRoots.of(build_dir=build_dir, source_root=source_dir)
    graph, warnings = target_graph(
        reply, roots, source_dir=source_dir, build_dir=build_dir, labels={}
    )
    assert warnings == ()
    by_name = {node.name: node for node in graph.nodes}
    defined = {
        name: (node.defined_at[0].file, node.defined_at[0].line, node.defined_at[0].command)
        for name, node in by_name.items()
    }
    top = _src("CMakeLists.txt")
    assert defined["a"] == (top, 30, "add_library")
    assert defined["b"] == (top, 39, "add_library")
    assert defined["c"] == (top, 49, "add_executable")

    (generated,) = [source for source in by_name["b"].sources if source.language]
    assert generated.path == RootedPath(root="build", path="gen_b.c")
    assert (generated.generated, generated.language) == (True, "C")

    by_id = {node.id: node.name for node in graph.nodes}
    links = {
        (by_id[edge.target], by_id[edge.dependency])
        for edge in graph.edges
        if edge.kind == "links" and edge.dependency is not None
    }
    assert links == {("b", "a"), ("c", "b")}
    link_b = next(e for e in graph.edges if e.kind == "links" and by_id[e.target] == "b")
    assert [(f.line, f.command) for f in link_b.backtrace[:1]] == [(40, "target_link_libraries")]


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_graph_has_the_dependency_chain(built_chain: BuiltChain) -> None:
    """For the chain fixture, every installed CMake reports a <- b <- c and a C compiler."""
    reply = read_reply(reply_dir(built_chain.project.build_dir))
    assert reply is not None

    graph = graph_from_reply(reply)
    by_name = {target.name: target for target in graph.targets}
    assert set(by_name) == {"a", "b", "c"}
    assert by_name["a"].type == by_name["b"].type == "SHARED_LIBRARY"
    assert by_name["c"].type == "EXECUTABLE"
    assert any(path.endswith("gen_b.c") for path in by_name["b"].sources)
    assert by_name["c"].artifacts == ("c",)

    edges_by_name = {
        (graph.target(dependent).name, graph.target(dependency).name)
        for dependent, dependency in graph.edges
    }
    assert {("b", "a"), ("c", "b")} <= edges_by_name

    (toolchain,) = toolchains_from_reply(reply)
    assert toolchain.language == "C"
    assert toolchain.compiler_id
    assert toolchain.compiler_path


@pytest.mark.cmake
@pytest.mark.slow
def test_query_written_after_generate_is_answered_by_the_next_configure(
    chain: CMakeProject,
) -> None:
    """The reply appears only once CMake has generated with the query in place."""
    chain.write_query(InstrumentationQuery(hooks=("postCMakeBuild",), callbacks=(chain.callback,)))
    chain.configure()
    assert read_reply(reply_dir(chain.build_dir)) is None

    write_query(chain.build_dir)
    assert read_reply(reply_dir(chain.build_dir)) is None

    chain.configure()
    assert read_reply(reply_dir(chain.build_dir)) is not None


def test_shared_query_entries_at_the_top_of_the_index_are_read(tmp_path: Path) -> None:
    """A shared query is answered at the top of the index; entries without a file are skipped."""
    reply_path = reply_dir(tmp_path)
    reply_path.mkdir(parents=True)
    (reply_path / "codemodel-v2-1.json").write_text(
        json.dumps({"paths": {"source": "/src", "build": "/build"}, "configurations": []})
    )
    (reply_path / "toolchains-v1-1.json").write_text(json.dumps({"toolchains": []}))
    index = {
        "reply": {
            "codemodel-v2": {"kind": "codemodel", "jsonFile": "codemodel-v2-1.json"},
            "toolchains-v1": {"kind": "toolchains", "jsonFile": "toolchains-v1-1.json"},
            "cache-v2": {"error": "not asked for"},
        }
    }
    (reply_path / "index-1.json").write_text(json.dumps(index))

    reply = read_reply(reply_path)
    assert reply is not None
    assert codemodel_paths(reply) == ("/src", "/build")
    assert reply.toolchains == {"toolchains": []}

    index["reply"]["codemodel-v2"] = {"error": "no codemodel"}
    (reply_path / "index-2.json").write_text(json.dumps(index))
    assert read_reply(reply_path) is None


def test_interface_and_imported_targets_are_nodes_with_their_interface_edges(
    tmp_path: Path,
) -> None:
    """``abstractTargets`` become nodes; an imported one gets a flag, an interface one a type."""
    reply = _write_reply(tmp_path)
    iface: Json = {
        "id": "iface::@1",
        "name": "iface",
        "type": "INTERFACE_LIBRARY",
        "abstract": True,
        "backtrace": 3,
        "backtraceGraph": BACKTRACE_GRAPH,
        "interfaceLinkLibraries": [{"id": "lib::@1", "backtrace": 5}],
        "interfaceCompileDependencies": [{"id": "lib::@1", "backtrace": 5}],
    }
    ext: Json = {
        "id": "ext::@1",
        "name": "ext",
        "type": "STATIC_LIBRARY",
        "abstract": True,
        "imported": True,
        "backtrace": 3,
        "backtraceGraph": BACKTRACE_GRAPH,
    }
    (reply / "target-iface.json").write_text(json.dumps(iface), encoding="utf-8")
    (reply / "target-ext.json").write_text(json.dumps(ext), encoding="utf-8")
    codemodel = json.loads((reply / "codemodel-v2.json").read_text())
    codemodel["configurations"][0]["abstractTargets"] = [
        {"id": "iface::@1", "name": "iface", "jsonFile": "target-iface.json"},
        {"id": "ext::@1", "name": "ext", "jsonFile": "target-ext.json"},
    ]
    (reply / "codemodel-v2.json").write_text(json.dumps(codemodel), encoding="utf-8")

    parsed = read_reply(reply)
    assert parsed is not None
    graph, _ = target_graph(parsed, _roots(), source_dir="/src", build_dir="/build", labels={})
    assert [(n.name, n.type, n.imported) for n in graph.nodes] == [
        ("lib", "STATIC_LIBRARY", False),
        ("app", "EXECUTABLE", False),
        ("iface", "INTERFACE_LIBRARY", False),
        ("ext", "STATIC_LIBRARY", True),
    ]
    from_iface = [(e.kind, e.dependency) for e in graph.edges if e.target == "iface::@1"]
    assert from_iface == [("links", "lib::@1"), ("compiles_with", "lib::@1")]


@pytest.mark.cmake
@pytest.mark.slow
def test_real_interface_library_is_a_node_and_the_generator_looks_through_it(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Every edge ends at a node, and an app that links an interface library depends on its deep."""
    project = make_project("interface", tmp_path, cmake_binary)
    write_query(project.build_dir)
    project.configure()
    reply = read_reply(reply_dir(project.build_dir))
    assert reply is not None
    source_dir, build_dir = codemodel_paths(reply)
    roots = PathRoots.of(build_dir=build_dir, source_root=source_dir)
    graph, _ = target_graph(reply, roots, source_dir=source_dir, build_dir=build_dir, labels={})

    by_id = {node.id: node for node in graph.nodes}
    assert {n.name: (n.type, n.imported) for n in graph.nodes} == {
        "app": ("EXECUTABLE", False),
        "deep": ("STATIC_LIBRARY", False),
        "iface": ("INTERFACE_LIBRARY", False),
        "ext": ("STATIC_LIBRARY", True),
    }
    assert all(e.dependency in by_id for e in graph.edges if e.dependency is not None)
    named = {
        (e.kind, by_id[e.target].name, by_id[e.dependency].name)
        for e in graph.edges
        if e.dependency is not None
    }
    assert ("links", "app", "iface") in named
    assert ("links", "iface", "deep") in named
    assert ("depends", "app", "deep") in named
