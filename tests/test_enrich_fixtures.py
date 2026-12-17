"""``longpole enrich`` over captures of the real fixture projects."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.enriched import Enriched, read_enriched
from tests.conftest import make_project
from tests.support.cmake import CMakeProject
from tests.support.runs import validate_enriched

pytestmark = [pytest.mark.cmake, pytest.mark.slow]


def _pipeline(
    project: CMakeProject,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    ctest: bool = False,
    install: bool = False,
) -> Enriched:
    """Enable, build (and test, install), assemble and enrich; the file must be valid."""
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    project.configure()
    project.build()
    if ctest:
        project.run_ctest()
    if install:
        project.install(tmp_path / "prefix")
    assert main(["assemble", "--store", str(store)]) == 0
    capsys.readouterr()
    assert main(["enrich", "--store", str(store)]) == 0
    run_id = capsys.readouterr().out.strip()
    directory = store / "runs" / run_id
    validate_enriched(directory)
    return read_enriched(directory)


def _kinds(enriched: Enriched) -> dict[str, list[str]]:
    kinds: dict[str, list[str]] = {}
    for entry in enriched.graph.nodes:
        if entry.node.type == "action":
            kinds.setdefault(entry.node.kind, []).append(entry.node.id)  # type: ignore[union-attr]
    return kinds


def _waits(enriched: Enriched) -> dict[tuple[str, str], tuple[str, tuple[int | None, ...]]]:
    """Wait edges as ``(waiter, waited)`` to the reason text and the lines of ``at``."""
    return {
        (e.edge.source, e.edge.target): (
            e.edge.reason.text,
            tuple(f.line for f in e.edge.reason.at),
        )
        for e in enriched.graph.edges
        if e.edge.type == "waited_for"
    }


def _short(id_: str) -> str:
    """Drop the File API hash from an id, so expectations stay readable."""
    return re.sub(r"::@[0-9a-f]+", "", id_)


def test_chain_links_wait_in_order_and_each_compile_waits_for_the_custom_before_it(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reasons name the target_link_libraries lines; a generator waits for the links before."""
    enriched = _pipeline(chain, tmp_path, capsys, install=True)
    waits = {(_short(w), _short(d)): v for (w, d), v in _waits(enriched).items()}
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
    assert len(_kinds(enriched)["install"]) == 1


def test_fanout_compiles_wait_for_all_eight_generators(
    tmp_path: Path, fanout: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """Eight customs are matched to the target, so main.c's compile waits for each of them."""
    enriched = _pipeline(fanout, tmp_path, capsys)
    customs = _kinds(enriched)["custom"]
    assert len(customs) == 8
    main_compile = next(i for i in _kinds(enriched)["compile"] if i.endswith(":source:main.c"))
    waited = {d for (w, d) in _waits(enriched) if w == main_compile}
    assert set(customs) <= waited


def test_with_tests_the_four_tests_ran_in_a_chain_and_know_their_lines(
    tmp_path: Path, with_tests: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ctest ran without -j; the failing test says so, and add_test lines are 9 to 12."""
    enriched = _pipeline(with_tests, tmp_path, capsys, ctest=True)
    chain = {
        (w, d) for (w, d), (text, _) in _waits(enriched).items() if "one after another" in text
    }
    assert chain == {
        ("test:medium", "test:fast"),
        ("test:slow", "test:medium"),
        ("test:failing", "test:slow"),
    }
    actions = {e.node.id: e.node for e in enriched.graph.nodes if e.node.type == "action"}
    assert actions["test:failing"].passed is False  # type: ignore[union-attr]
    assert actions["test:fast"].passed is True  # type: ignore[union-attr]
    lines = {
        e.edge.source: e.edge.reason.at[0].line
        for e in enriched.graph.edges
        if e.edge.type == "defined_in"
    }
    assert lines == {"test:fast": 9, "test:medium": 10, "test:slow": 11, "test:failing": 12}


def test_workflow_test_belongs_to_its_program_and_waited_for_the_link_across_sessions(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The test session reads the program the build session linked; there is one install."""
    workflow = make_project("workflow", tmp_path, cmake_on_path)
    enriched = _pipeline(workflow, tmp_path, capsys, ctest=True, install=True)
    waits = {(_short(w), _short(d)) for w, d in _waits(enriched)}
    assert ("test:hello_runs", "link:hello") in waits
    belongs = {
        (_short(e.edge.source), _short(e.edge.target))
        for e in enriched.graph.edges
        if e.edge.type == "belongs_to"
    }
    assert ("test:hello_runs", "target:hello") in belongs
    assert _kinds(enriched)["install"] == ["install"]


def test_interface_the_link_waits_for_the_library_behind_an_interface_library(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """In app -> iface -> deep, CMake's own ``depends`` of app names deep and not iface."""
    interface = make_project("interface", tmp_path, cmake_on_path)
    enriched = _pipeline(interface, tmp_path, capsys)
    waits = {(_short(w), _short(d)): v for (w, d), v in _waits(enriched).items()}
    assert waits[("link:app", "link:deep")][0] == "CMake orders app after deep"


def test_codegen_a_compile_waits_for_the_header_a_custom_target_owns(
    tmp_path: Path, cmake_on_path: Path, generator: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """``headers`` lists ``hdr.h.rule`` and no ``hdr.h``; the rule file ties the command to it."""
    codegen = make_project("codegen", tmp_path, cmake_on_path, generator)
    enriched = _pipeline(codegen, tmp_path, capsys)
    customs = _kinds(enriched)["custom"]
    assert len(customs) == 1 and customs[0].endswith("hdr.h")
    belongs = {
        (_short(e.edge.source), _short(e.edge.target)): e.edge.reason.text
        for e in enriched.graph.edges
        if e.edge.type == "belongs_to" and e.by == "core.custom"
    }
    assert [t for (_, t) in belongs] == ["target:headers"]
    assert "hdr.h.rule as a source" in next(iter(belongs.values()))
    waits = {(_short(w), _short(d)) for w, d in _waits(enriched)}
    assert ("compile:uses_hdr:source:main.c", customs[0]) in waits
