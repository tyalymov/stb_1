"""The target graph comes out of the File API reply, test definitions out of ctest's listing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cmake import fileapi  # pytest would collect an imported tests_from_listing
from longpole.cmake.fileapi import read_reply, reply_dir, target_graph
from longpole.cmake.tooling import ctest_show_only
from longpole.errors import FileApiError
from longpole.jsonfields import FieldError, Json
from longpole.paths import PathRoots, RootedPath
from longpole.run import Frame
from tests.conftest import make_project
from tests.support.cmake import InstrumentationQuery
from tests.support.text import normalize


def test_no_reply_directory_means_no_reply(tmp_path: Path) -> None:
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
    build_dir: Path, *, answered: bool = True, configurations: tuple[str, ...] = ("",)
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
    answers: Json = {"codemodel-v2": {"kind": "codemodel", "jsonFile": "codemodel-v2.json"}}
    index: Json = {"reply": answers if answered else {}}
    for name, document in [
        ("target-lib.json", lib),
        ("target-app.json", app),
        ("codemodel-v2.json", codemodel),
        ("index-2026-10-31T00-00-00-0000.json", index),
    ]:
        (reply / name).write_text(json.dumps(document), encoding="utf-8")
    return reply


def _roots() -> PathRoots:
    return PathRoots.of(source=["/src"], build=["/build"])


def test_an_index_without_the_codemodel_is_no_reply(tmp_path: Path) -> None:
    """An index that lists no codemodel means CMake never saw the query."""
    _write_reply(tmp_path, answered=False)
    assert read_reply(reply_dir(tmp_path)) is None


def test_broken_reply_file_is_a_file_api_error(tmp_path: Path) -> None:
    reply = _write_reply(tmp_path)
    (reply / "target-app.json").write_text("{not json", encoding="utf-8")
    loaded = read_reply(reply_dir(tmp_path))
    assert loaded is not None
    with pytest.raises(FileApiError) as caught:
        target_graph(loaded, _roots(), labels={})
    message = normalize(str(caught.value))
    assert f"File API codemodel in {loaded.reply_dir}: not JSON" in message


def _src(path: str) -> RootedPath:
    return RootedPath(root="source", path=path)


def test_targets_come_with_paths_languages_labels_and_where_they_were_defined(
    tmp_path: Path,
) -> None:
    """Sources are rooted against the source dir and take the language of their compile group."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, warnings = target_graph(reply, _roots(), labels={"app": ("ui",)})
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
    """``-lm`` is no target, so the edge carries the fragment."""
    _write_reply(tmp_path)
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, _ = target_graph(reply, _roots(), labels={})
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
    graph, _ = target_graph(reply, _roots(), labels={})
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


@pytest.mark.parametrize(("configuration", "warned"), [("Release", False), (None, True)])
def test_a_multi_config_codemodel_warns_when_no_configuration_is_named(
    tmp_path: Path, configuration: str | None, warned: bool
) -> None:
    """Targets would repeat per configuration; one copy is kept."""
    _write_reply(tmp_path, configurations=("Debug", "Release"))
    reply = read_reply(reply_dir(tmp_path))
    assert reply is not None
    graph, warnings = target_graph(reply, _roots(), labels={}, configuration=configuration)
    assert [node.name for node in graph.nodes] == ["lib", "app"]
    read_first = "2 configurations in the codemodel; read the first, 'Debug'"
    assert [normalize(w) for w in warnings] == ([read_first] if warned else [])


@pytest.mark.cmake
def test_real_chain_run_graph_has_edges_definitions_and_generated_sources(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """On a real CMake: b links a, c links b, with the CMakeLists lines of the chain project."""
    chain = make_project("chain", tmp_path, cmake_binary)
    chain.write_file_api_query()
    chain.configure()
    reply = read_reply(reply_dir(chain.build_dir))
    assert reply is not None
    roots = PathRoots.of(source=[reply.source_dir], build=[reply.build_dir])
    graph, warnings = target_graph(reply, roots, labels={})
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
def test_query_written_after_generate_is_answered_by_the_next_configure(
    tmp_path: Path, cmake_binary: Path
) -> None:
    chain = make_project("chain", tmp_path, cmake_binary)
    chain.write_query(InstrumentationQuery(hooks=("postCMakeBuild",), callbacks=(chain.callback,)))
    chain.configure()
    assert read_reply(reply_dir(chain.build_dir)) is None

    chain.write_file_api_query()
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
    index = {
        "reply": {
            "codemodel-v2": {"kind": "codemodel", "jsonFile": "codemodel-v2-1.json"},
            "cache-v2": {"error": "not asked for"},
        }
    }
    (reply_path / "index-1.json").write_text(json.dumps(index))

    reply = read_reply(reply_path)
    assert reply is not None
    assert (reply.source_dir, reply.build_dir) == ("/src", "/build")

    index["reply"]["codemodel-v2"] = {"error": "no codemodel"}
    (reply_path / "index-2.json").write_text(json.dumps(index))
    assert read_reply(reply_path) is None


def test_interface_and_imported_targets_are_nodes_with_their_interface_edges(
    tmp_path: Path,
) -> None:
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
    graph, _ = target_graph(parsed, _roots(), labels={})
    assert [(n.name, n.type, n.imported) for n in graph.nodes] == [
        ("lib", "STATIC_LIBRARY", False),
        ("app", "EXECUTABLE", False),
        ("iface", "INTERFACE_LIBRARY", False),
        ("ext", "STATIC_LIBRARY", True),
    ]
    from_iface = [(e.kind, e.dependency) for e in graph.edges if e.target == "iface::@1"]
    assert from_iface == [("links", "lib::@1"), ("compiles_with", "lib::@1")]


def _listing() -> Json:
    return {
        "kind": "ctestInfo",
        "backtraceGraph": {
            "files": ["/src/CMakeLists.txt"],
            "commands": ["add_test"],
            "nodes": [
                {"file": 0},
                {"file": 0, "line": 7, "command": 0, "parent": 0},
                {"file": 0, "line": 9, "command": 0, "parent": 0},
            ],
        },
        "tests": [
            {
                "name": "runs",
                "config": "Debug",
                "command": ["/build/hello", "--fast"],
                "backtrace": 1,
                "properties": [
                    {"name": "WORKING_DIRECTORY", "value": "/build"},
                    {"name": "ENVIRONMENT", "value": ["A=1"]},
                ],
            },
            {
                "name": "bare",
                "backtrace": 2,
                "properties": [{"name": "WORKING_DIRECTORY", "value": "sub"}],
            },
        ],
    }


def test_a_test_has_its_command_program_directory_and_definition() -> None:
    """The program is argv[0] as a rooted path, so a test can be matched to an artifact."""
    runs, _ = fileapi.tests_from_listing(_listing(), _roots(), build_dir="/build")
    assert runs.name == "runs"
    assert runs.config == "Debug"
    assert runs.argv == ("/build/hello", "--fast")
    assert runs.program == RootedPath(root="build", path="hello")
    assert runs.working_dir == RootedPath(root="build", path=".")
    assert runs.defined_at == (Frame(file=_src("CMakeLists.txt"), line=7, command="add_test"),)
    assert runs.properties == {"WORKING_DIRECTORY": "/build", "ENVIRONMENT": ["A=1"]}


def test_a_test_without_a_command_has_no_argv_and_a_relative_directory_is_under_the_build() -> None:
    _, bare = fileapi.tests_from_listing(_listing(), _roots(), build_dir="/build")
    assert bare.argv is None
    assert bare.program is None
    assert bare.config is None
    assert bare.working_dir == RootedPath(root="build", path="sub")


def test_a_listing_with_no_tests_is_empty() -> None:
    assert fileapi.tests_from_listing({"tests": []}, _roots(), build_dir="/build") == ()


def test_a_broken_listing_is_a_field_error() -> None:
    with pytest.raises(FieldError, match="field 'name'"):
        fileapi.tests_from_listing({"tests": [{"command": []}]}, _roots(), build_dir="/build")


@pytest.mark.cmake
def test_the_real_listing_of_the_with_tests_project(tmp_path: Path, cmake_binary: Path) -> None:
    """Four tests, defined on lines 9 to 12 of the project's CMakeLists.txt."""
    with_tests = make_project("with_tests", tmp_path, cmake_binary)
    with_tests.configure()
    listing = ctest_show_only(
        with_tests.ctest, with_tests.build_dir, store_dir=with_tests.build_dir / ".longpole"
    )
    document = json.loads(listing)
    roots = PathRoots.of(source=[str(with_tests.source_dir)], build=[str(with_tests.build_dir)])
    tests = fileapi.tests_from_listing(document, roots, build_dir=str(with_tests.build_dir))
    assert [test.name for test in tests] == ["fast", "medium", "slow", "failing"]
    top = _src("CMakeLists.txt")
    for test, line in zip(tests, (9, 10, 11, 12), strict=True):
        assert test.defined_at == (Frame(file=top, line=line, command="add_test"),)
        assert test.argv is not None
        assert test.argv[1:3] in (
            ("-E", "sleep"),
            ("-P", str(with_tests.source_dir / "fail.cmake")),
        )
        assert test.working_dir == RootedPath(root="build", path=".")
    assert tests[0].argv is not None
    assert tests[0].program is not None
    assert tests[0].program.root == "external"
