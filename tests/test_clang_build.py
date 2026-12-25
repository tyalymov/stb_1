"""The clang_headers test project, built by Clang, goes through every stage with the clang plugin.

The e2e reports show only the plugin's status. These tests check what the
plugin adds to the graph: discovered reads of headers and ``ext.clang``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from longpole import records
from longpole.cli import main
from longpole.graphtypes import ActionNode
from longpole.plugins import clang
from longpole.run import Run
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject
from tests.support.reports import validate_report
from tests.support.runs import EdgeEntry, Graph, analysed
from tests.support.text import normalize
from tests.support.tools import require_tool

pytestmark = [pytest.mark.cmake, pytest.mark.slow]

PLUGINS = "--plugins=clang"


def _is_compile(node: object) -> bool:
    return isinstance(node, ActionNode) and node.kind == "compile"


@dataclass(frozen=True, kw_only=True)
class Built:
    """One build of the test project, analyzed with ``clang``.

    Attributes:
        store: The store the build was recorded in.
        run: The run of the build.
        graph: The graph the plugins built over it, in memory.
        report: The report ``analyze`` printed.
    """

    store: Path
    run: Run
    graph: Graph
    report: dict[str, Any]

    @property
    def clang(self) -> dict[str, Any]:
        """The status of ``clang`` in the report."""
        (status,) = (p for p in self.report["plugins"] if p["id"] == "clang")
        return status

    def reads(self, name: str) -> list[EdgeEntry]:
        """The discovered reads of the header whose path ends with ``name``."""
        return [
            e
            for e in self.graph.edges
            if e.edge.kind == "discovered" and e.edge.source.endswith(name)
        ]


def _build(
    tmp_path: Path,
    cmake_on_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    default_granularity: bool = False,
) -> Built:
    """Capture a build with ``-ftime-trace``, then analyze it with ``clang``.

    The report comes from ``analyze``; the graph, which ``analyze`` keeps to itself,
    is built again in memory the same way. ``enable`` asks the CMake on ``PATH``
    which query to write, so that CMake must be the one that builds.
    """
    if cmake_version_of(cmake_on_path)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project: CMakeProject = make_project("clang_headers", tmp_path, cmake_on_path)
    if default_granularity:
        lists = project.source_dir / "CMakeLists.txt"
        lists.write_text(
            lists.read_text("utf-8").replace(" -ftime-trace-granularity=0", ""), encoding="utf-8"
        )
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    # The project adds -ftime-trace only for Clang, and the default C++ compiler on Linux is GCC.
    clang_cxx = require_tool("clang++")
    project.configure(f"-DCMAKE_CXX_COMPILER={clang_cxx}")
    project.build()
    capsys.readouterr()
    assert main(["analyze", "--store", str(store), PLUGINS, "--output-format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    where = Store(store)
    validate_report(where.report_path(where.find_build()))
    run = records.load(where, where.find_build(), repo_root=None)
    graph = analysed(run, clang.PLUGIN).graph
    return Built(store=store, run=run, graph=graph, report=report)


@pytest.fixture
def built(tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]) -> Built:
    """The test project at granularity 0, as it sets itself."""
    return _build(tmp_path, cmake_on_path, capsys)


def test_the_default_granularity_keeps_fewer_edges_and_the_plugin_still_works(
    built: Built, tmp_path_factory: pytest.TempPathFactory, cmake_on_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """Short includes are dropped at 500 us, but heavy.hpp stays in both compiles."""
    coarse = _build(
        tmp_path_factory.mktemp("coarse"), cmake_on_path, capsys, default_granularity=True
    )

    def edges(run: Built) -> int:
        return sum(1 for e in run.graph.edges if e.edge.kind == "discovered")

    assert edges(coarse) < edges(built)
    assert len(coarse.reads("include/heavy.hpp")) == 2
    assert coarse.clang["status"] == "ok"


def test_every_compile_has_its_phases(built: Built) -> None:
    """Each of the three compiles carries the compiler time its trace holds."""
    compiles = [e for e in built.graph.nodes if _is_compile(e.node)]
    assert len(compiles) == 3
    for entry in compiles:
        assert entry.ext["clang"]["compiler_us"] > 0  # type: ignore[index]
    assert (built.clang["status"], built.clang["warnings"]) == ("ok", [])
    assert "clang" not in built.report["sections"]


def test_the_heavy_header_costs_more_and_both_are_in_two_compiles(built: Built) -> None:
    """heavy.hpp is the expensive one; a.cpp and b.cpp include it, a.cpp and c.cpp the light one."""
    heavy, light = built.reads("include/heavy.hpp"), built.reads("include/light.hpp")
    assert (len(heavy), len(light)) == (2, 2)

    def us(reads: list[EdgeEntry]) -> int:
        return sum(e.ext["clang"]["us"] for e in reads)  # type: ignore[index,misc]

    assert us(heavy) > us(light)


def test_a_compile_reads_only_the_headers_it_included(built: Built) -> None:
    """c.cpp includes light.hpp alone, so it has no discovered read of heavy.hpp."""
    edges = {
        (e.edge.source, e.edge.target) for e in built.graph.edges if e.edge.kind == "discovered"
    }
    heavy = "file:source:include/heavy.hpp"
    light = "file:source:include/light.hpp"
    by_source = {
        e.node.source.path: e.node.id
        for e in built.graph.nodes
        if isinstance(e.node, ActionNode) and e.node.kind == "compile" and e.node.source
    }
    assert by_source.keys() == {"a.cpp", "b.cpp", "c.cpp"}
    assert edges == {
        (heavy, by_source["a.cpp"]),
        (light, by_source["a.cpp"]),
        (heavy, by_source["b.cpp"]),
        (light, by_source["c.cpp"]),
    }


def test_each_compile_command_points_at_its_trace(built: Built) -> None:
    """The three compile commands each carry the trace file the clang plugin reads."""
    compiles = [c for c in built.run.commands if c.role == "compile"]
    assert len(compiles) == 3
    assert all(c.trace is not None and c.trace.is_file() for c in compiles)


def test_export_works_with_clang_selected(built: Built, capsys: pytest.CaptureFixture[str]) -> None:
    """The plugin draws nothing, so the core exporters print the report as without it."""
    for extra in ([], ["--markdown=-"]):
        capsys.readouterr()
        assert main(["export", "--store", str(built.store), PLUGINS, *extra]) == 0
        assert "critical path" in normalize(capsys.readouterr().out)
