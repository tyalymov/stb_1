"""The execution graph of captures of the real fixture projects."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from longpole import records
from longpole.cli import main
from longpole.plugins import clang
from longpole.plugins.api import AnalyzeHook
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject, clang_with_traces
from tests.support.runs import Graph, analysed

pytestmark = [pytest.mark.cmake, pytest.mark.slow]


def _pipeline(
    project: CMakeProject,
    tmp_path: Path,
    *plugins: AnalyzeHook,
    ctest: bool = False,
    install: bool = False,
    configure: Sequence[str] = (),
) -> Graph:
    """Enable, build (and test, install), then the graph the core and the plugins built."""
    store = Store(tmp_path / "store")
    assert main(["enable", str(project.build_dir), "--store", str(store.root)]) == 0
    project.configure(*configure)
    project.build()
    if ctest:
        project.run_ctest()
    if install:
        project.install(tmp_path / "prefix")
    run = records.load(store, store.find_build(), repo_root=None)
    result = analysed(run, *plugins)
    return result.graph


def _kinds(graph: Graph) -> dict[str, list[str]]:
    kinds: dict[str, list[str]] = {}
    for entry in graph.nodes:
        if entry.node.type == "action":
            kinds.setdefault(entry.node.kind, []).append(entry.node.id)  # type: ignore[union-attr]
    return kinds


def _waits(graph: Graph) -> dict[tuple[str, str], tuple[str, tuple[int | None, ...]]]:
    """Wait edges as ``(waiter, waited)`` to the reason text and the lines of ``at``."""
    return {
        (e.edge.source, e.edge.target): (
            e.edge.reason.text,
            tuple(f.line for f in e.edge.reason.at),
        )
        for e in graph.edges
        if e.edge.type == "waited_for"
    }


def _causes(graph: Graph) -> dict[tuple[str, str], str | None]:
    """The cause of each wait, by ``(waiter, waited)`` with the File API hashes dropped."""
    return {
        (_short(e.edge.source), _short(e.edge.target)): e.edge.cause
        for e in graph.edges
        if e.edge.type == "waited_for"
    }


def _short(id_: str) -> str:
    """Drop the File API hash from an id, so expectations stay readable."""
    return re.sub(r"::@[0-9a-f]+", "", id_)


def test_chain_links_wait_in_order_and_each_compile_waits_for_the_custom_before_it(
    tmp_path: Path, chain: CMakeProject
) -> None:
    """The reasons name the target_link_libraries lines; a generator waits for the links before."""
    graph = _pipeline(chain, tmp_path, install=True)
    waits = {(_short(w), _short(d)): v for (w, d), v in _waits(graph).items()}
    assert waits[("link:b", "link:a")] == (
        "b links a (CMakeLists.txt:40 target_link_libraries)",
        (40,),
    )
    assert waits[("link:c", "link:b")] == (
        "c links b (CMakeLists.txt:50 target_link_libraries)",
        (50,),
    )
    assert ("compile:b:build:gen_b.c", "custom:build:gen_a.c") in waits
    assert ("compile:c:build:gen_c.c", "custom:build:gen_b.c") in waits
    assert {(w, d) for w, d in waits if w.startswith("custom:")} == {
        ("custom:build:gen_b.c", "link:a"),
        ("custom:build:gen_c.c", "link:a"),
        ("custom:build:gen_c.c", "link:b"),
    }
    assert len(_kinds(graph)["install"]) == 1


def test_fanout_compiles_wait_for_all_eight_generators(
    tmp_path: Path, fanout: CMakeProject
) -> None:
    """Eight customs are matched to the target, so main.c's compile waits for each of them."""
    graph = _pipeline(fanout, tmp_path)
    customs = _kinds(graph)["custom"]
    assert len(customs) == 8
    main_compile = next(i for i in _kinds(graph)["compile"] if i.endswith(":source:main.c"))
    waited = {d for (w, d) in _waits(graph) if w == main_compile}
    assert set(customs) <= waited


def test_with_tests_the_four_tests_ran_in_a_chain_and_know_their_lines(
    tmp_path: Path, with_tests: CMakeProject
) -> None:
    """Ctest ran without -j; the failing test says so, and add_test lines are 9 to 12."""
    graph = _pipeline(with_tests, tmp_path, ctest=True)
    chain = {(w, d) for (w, d), (text, _) in _waits(graph).items() if "one after another" in text}
    assert chain == {
        ("test:medium", "test:fast"),
        ("test:slow", "test:medium"),
        ("test:failing", "test:slow"),
    }
    actions = {e.node.id: e.node for e in graph.nodes if e.node.type == "action"}
    assert actions["test:failing"].passed is False  # type: ignore[union-attr]
    assert actions["test:fast"].passed is True  # type: ignore[union-attr]
    lines = {
        e.edge.source: e.edge.reason.at[0].line for e in graph.edges if e.edge.type == "defined_in"
    }
    assert lines == {"test:fast": 9, "test:medium": 10, "test:slow": 11, "test:failing": 12}


def test_workflow_test_belongs_to_its_program_and_waited_for_the_link_across_sessions(
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """The test session reads the program the build session linked; there is one install."""
    workflow = make_project("workflow", tmp_path, cmake_on_path)
    graph = _pipeline(workflow, tmp_path, ctest=True, install=True)
    waits = {(_short(w), _short(d)) for w, d in _waits(graph)}
    assert ("test:hello_runs", "link:hello") in waits
    belongs = {
        (_short(e.edge.source), _short(e.edge.target))
        for e in graph.edges
        if e.edge.type == "belongs_to"
    }
    assert ("test:hello_runs", "target:hello") in belongs
    assert _kinds(graph)["install"] == ["install"]


def test_interface_the_link_waits_for_the_library_behind_an_interface_library(
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """In app -> iface -> deep, CMake's own ``depends`` of app names deep and not iface."""
    interface = make_project("interface", tmp_path, cmake_on_path)
    graph = _pipeline(interface, tmp_path)
    waits = {(_short(w), _short(d)): v for (w, d), v in _waits(graph).items()}
    assert waits[("link:app", "link:deep")][0] == "CMake orders app after deep"


def test_codegen_a_compile_waits_for_the_header_a_custom_target_owns(
    tmp_path: Path, cmake_on_path: Path, generator: str
) -> None:
    """``headers`` lists ``hdr.h.rule`` and no ``hdr.h``; the rule file ties the command to it."""
    codegen = make_project("codegen", tmp_path, cmake_on_path, generator)
    graph = _pipeline(codegen, tmp_path)
    customs = _kinds(graph)["custom"]
    assert len(customs) == 1 and customs[0].endswith("hdr.h")
    belongs = {
        (_short(e.edge.source), _short(e.edge.target)): e.edge.reason.text
        for e in graph.edges
        if e.edge.type == "belongs_to" and e.edge.source.startswith("custom:")
    }
    assert [t for (_, t) in belongs] == ["target:headers"]
    assert "hdr.h.rule as a source" in next(iter(belongs.values()))
    waits = {(_short(w), _short(d)) for w, d in _waits(graph)}
    assert ("compile:uses_hdr:source:main.c", customs[0]) in waits
    assert _causes(graph)["compile:uses_hdr:source:main.c", customs[0]] == "order"


def test_codegen_with_clang_traces_the_compile_waits_for_the_header_by_the_file_rule(
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """The trace names hdr.h, so clang adds the read that the file rule orders by."""
    if cmake_version_of(cmake_on_path)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    codegen = make_project("codegen", tmp_path, cmake_on_path)
    graph = _pipeline(
        codegen, tmp_path, clang.PLUGIN, configure=clang_with_traces(every_event=True)
    )
    (custom,) = _kinds(graph)["custom"]
    pair = ("compile:uses_hdr:source:main.c", _short(custom))
    assert _causes(graph)[pair] == "data"
    reasons = {(_short(w), _short(d)): text for (w, d), (text, _) in _waits(graph).items()}
    assert reasons[pair] == "compile main.c reads hdr.h, written by custom command hdr.h"
