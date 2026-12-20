"""The clang_headers fixture, built by Clang, goes through every stage with the clang plugin."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from longpole.assemble import assemble_run, select_pass
from longpole.cli import main
from longpole.enriched import ActionNode, Graph
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, ASSEMBLE, ENRICH
from longpole.run import Run
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject
from tests.support.reports import validate_report
from tests.support.runs import analysed

pytestmark = [pytest.mark.cmake, pytest.mark.slow]

PLUGINS = "--plugins=core.*,clang"


def _is_compile(node: object) -> bool:
    return isinstance(node, ActionNode) and node.kind == "compile"


@dataclass(frozen=True, kw_only=True)
class Built:
    """One build of the fixture, analyzed with ``clang``.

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
        """The data of the ``clang`` section."""
        data: dict[str, Any] = self.report["sections"]["clang"]["data"]
        return data

    def header(self, name: str) -> dict[str, Any]:
        """The ranked entry of the header called ``name``."""
        (entry,) = (h for h in self.clang["headers"] if h["path"]["path"].endswith(name))
        return entry


def _build(
    tmp_path: Path,
    cmake_binary: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    default_granularity: bool = False,
) -> Built:
    """Capture a build with ``-ftime-trace``, then analyze it with ``clang``.

    The report comes from ``analyze``; the graph, which ``analyze`` keeps to itself,
    is built again in memory the same way.
    """
    if cmake_version_of(cmake_binary)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project: CMakeProject = make_project("clang_headers", tmp_path, cmake_binary)
    if default_granularity:
        lists = project.source_dir / "CMakeLists.txt"
        lists.write_text(
            lists.read_text("utf-8").replace(" -ftime-trace-granularity=0", ""), encoding="utf-8"
        )
    store = tmp_path / "store"
    assert main(["enable", str(project.build_dir), "--store", str(store)]) == 0
    configured = project.configure()
    if "Clang" not in configured.stdout:  # matches AppleClang too
        pytest.skip("-ftime-trace is a Clang flag")
    project.build()
    capsys.readouterr()
    assert main(["analyze", "--store", str(store), PLUGINS, "--output-format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    where = Store(store)
    validate_report(where.report_path(where.find_build()))
    plugins = engine.select(PLUGINS.removeprefix("--plugins="), ASSEMBLE, ENRICH, ANALYZE)
    run = assemble_run(where, select_pass(where, "latest"), plugins, repo_root=None)
    graph = analysed(run, *plugins).graph
    return Built(store=store, run=run, graph=graph, report=report)


@pytest.fixture
def built(tmp_path: Path, cmake_binary: Path, capsys: pytest.CaptureFixture[str]) -> Built:
    """The fixture at granularity 0, as the project sets it."""
    return _build(tmp_path, cmake_binary, capsys)


def test_the_default_granularity_keeps_fewer_edges_and_the_plugin_still_works(
    built: Built, tmp_path_factory: pytest.TempPathFactory, cmake_binary: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """Short includes are dropped at 500 us, but heavy.hpp stays and the section is drawn."""
    coarse = _build(
        tmp_path_factory.mktemp("coarse"), cmake_binary, capsys, default_granularity=True
    )

    def edges(run: Built) -> int:
        return sum(1 for e in run.graph.edges if e.edge.type == "clang.includes")

    assert edges(coarse) < edges(built)
    assert coarse.header("include/heavy.hpp")["tus"] == 2
    assert coarse.clang["traced"] == 3


def test_every_compile_has_its_phases(built: Built) -> None:
    """Each of the three compiles carries the compiler time its trace holds."""
    compiles = [e for e in built.graph.nodes if _is_compile(e.node)]
    assert len(compiles) == 3
    for entry in compiles:
        assert entry.ext["clang"]["compiler_us"] > 0  # type: ignore[index]
    assert built.clang["traced"] == 3
    assert built.clang["untraced"] == 0
    assert built.clang["hints"] == []


def test_the_heavy_header_ranks_first_and_both_are_in_two_compiles(built: Built) -> None:
    """heavy.hpp is the expensive one; a.cpp and b.cpp include it, a.cpp and c.cpp the light one."""
    heavy, light = built.header("include/heavy.hpp"), built.header("include/light.hpp")
    assert heavy["tus"] == 2
    assert light["tus"] == 2
    assert heavy["total_us"] > light["total_us"]
    assert built.clang["headers"][0] == heavy
    assert heavy["worst"] != light["worst"] or heavy["max_us"] > light["max_us"]


def test_a_compile_has_an_edge_only_to_the_headers_it_included(built: Built) -> None:
    """c.cpp includes light.hpp alone, so no edge leads from it to heavy.hpp."""
    edges = {
        (e.edge.source, e.edge.target) for e in built.graph.edges if e.edge.type == "clang.includes"
    }
    heavy = "clang.header:source:include/heavy.hpp"
    light = "clang.header:source:include/light.hpp"
    by_source = {
        e.node.source.path: e.node.id
        for e in built.graph.nodes
        if isinstance(e.node, ActionNode) and e.node.kind == "compile" and e.node.source
    }
    assert by_source.keys() == {"a.cpp", "b.cpp", "c.cpp"}
    assert edges == {
        (by_source["a.cpp"], heavy),
        (by_source["a.cpp"], light),
        (by_source["b.cpp"], heavy),
        (by_source["c.cpp"], light),
    }


def test_each_compile_command_points_at_its_trace(built: Built) -> None:
    """The three compile commands each carry the trace file the clang plugin reads."""
    compiles = [c for c in built.run.commands if c.role == "compile"]
    assert len(compiles) == 3
    assert all(c.trace is not None and c.trace.is_file() for c in compiles)


def test_export_draws_the_table_with_the_whole_selection(
    built: Built, capsys: pytest.CaptureFixture[str]
) -> None:
    """With ``core.*,clang`` the section is drawn as a table, in both formats."""
    for extra in ([], ["--markdown=-"]):
        capsys.readouterr()
        assert main(["export", "--store", str(built.store), PLUGINS, *extra]) == 0
        assert "heavy.hpp" in capsys.readouterr().out


def test_export_with_clang_alone_draws_only_its_section(
    built: Built, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report records ``core.actions`` as ok, so ``clang`` alone is enough."""
    capsys.readouterr()
    assert main(["export", "--store", str(built.store), "--plugins=clang"]) == 0
    out = capsys.readouterr().out
    assert "heavy.hpp" in out
    assert "critical path" not in out
