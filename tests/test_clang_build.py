"""The clang_headers test project, built by Clang and reported with the clang plugin.

The e2e queries pin which headers each compile reads. These tests check what
the e2e files cannot: the times in ``ext.clang``, and what the default
granularity leaves out.
"""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from longpole import database
from longpole.cli import main
from longpole.database import Value
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject, recording_options
from tests.support.tools import require_tool

pytestmark = [pytest.mark.cmake, pytest.mark.slow]

_READS = """
SELECT source.key, target.key, x.data
FROM edges e
JOIN edge_reads r ON r.edge_id = e.id AND r.kind = 'discovered'
JOIN nodes source ON source.id = e.source_id
JOIN nodes target ON target.id = e.target_id
JOIN plugins p ON p.id = e.plugin_id AND p.name = 'clang'
JOIN ext x ON x.edge_id = e.id AND x.plugin_id = p.id
"""


@dataclass(frozen=True, kw_only=True)
class Built:
    """One build of the test project, reported with ``clang``.

    Attributes:
        report: The report database.
    """

    report: Path

    def rows(self, sql: str) -> list[tuple[Value, ...]]:
        """Every row a query on the report gives."""
        with closing(database.open_read_only(self.report)) as conn:
            return database.read(conn, sql).rows

    def reads(self, name: str) -> list[dict[str, Any]]:
        """The ``ext.clang`` of each discovered read of the header whose key ends with ``name``."""
        return [
            json.loads(str(data))
            for header, _, data in self.rows(_READS)
            if str(header).endswith(name)
        ]

    def compiles(self) -> dict[str, str]:
        """The source path of each compile action, to its key."""
        found = self.rows(
            "SELECT DISTINCT p.path, n.key FROM actions a JOIN nodes n ON n.id = a.node_id"
            " JOIN commands c ON c.action_id = a.node_id JOIN paths p ON p.id = c.source_path_id"
            " WHERE a.kind = 'compile'"
        )
        return {str(path): str(key) for path, key in found}


def _build(
    tmp_path: Path,
    cmake_binary: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    default_granularity: bool = False,
) -> Built:
    """Capture a build with ``-ftime-trace``, then report it with ``clang``."""
    if cmake_version_of(cmake_binary)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project: CMakeProject = make_project("clang_headers", tmp_path, cmake_binary)
    if default_granularity:
        lists = project.source_dir / "CMakeLists.txt"
        lists.write_text(
            lists.read_text("utf-8").replace(" -ftime-trace-granularity=0", ""), encoding="utf-8"
        )
    store = tmp_path / "store"
    # The project adds -ftime-trace only for Clang, and the default C++ compiler on Linux is GCC.
    clang_cxx = require_tool("clang++")
    project.configure(*recording_options(store), f"-DCMAKE_CXX_COMPILER={clang_cxx}")
    project.build()
    report = tmp_path / "report.db"
    capsys.readouterr()
    code = main(["report", str(store), "--plugins=clang", "--output", str(report)])
    assert code == 0, capsys.readouterr().err
    return Built(report=report)


@pytest.fixture
def built(tmp_path: Path, cmake_binary: Path, capsys: pytest.CaptureFixture[str]) -> Built:
    """The test project at granularity 0, as it sets itself."""
    return _build(tmp_path, cmake_binary, capsys)


def test_the_default_granularity_keeps_fewer_edges_and_the_plugin_still_works(
    built: Built, tmp_path_factory: pytest.TempPathFactory, cmake_binary: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """Short includes are dropped at 500 us, but heavy.hpp stays in both compiles."""
    coarse = _build(
        tmp_path_factory.mktemp("coarse"), cmake_binary, capsys, default_granularity=True
    )
    assert len(coarse.rows(_READS)) < len(built.rows(_READS))
    assert len(coarse.reads("include/heavy.hpp")) == 2
    assert coarse.rows("SELECT status FROM plugins WHERE name = 'clang'") == [("ok",)]


def test_every_compile_has_its_phases_from_its_own_trace(built: Built) -> None:
    """Each of the three compile commands had a trace, and its action carries the times."""
    found = built.rows(
        "SELECT json_extract(x.data, '$.compiler_us') > 0,"
        " json_array_length(x.data, '$.phases') > 0"
        " FROM commands c JOIN ext x ON x.node_id = c.action_id"
        " JOIN plugins p ON p.id = x.plugin_id AND p.name = 'clang'"
        " WHERE c.role = 'compile'"
    )
    assert found == [(1, 1)] * 3
    assert built.rows("SELECT status, message FROM plugins") == [("ok", None)]
    assert built.rows("SELECT text FROM warnings WHERE source = 'plugin'") == []


def test_the_heavy_header_costs_more_and_both_are_in_two_compiles(built: Built) -> None:
    """heavy.hpp is the expensive one; a.cpp and b.cpp include it, a.cpp and c.cpp the light one."""
    heavy, light = built.reads("include/heavy.hpp"), built.reads("include/light.hpp")
    assert (len(heavy), len(light)) == (2, 2)
    assert sum(read["us"] for read in heavy) > sum(read["us"] for read in light)


def test_a_compile_reads_only_the_headers_it_included(built: Built) -> None:
    """c.cpp includes light.hpp alone, so it has no discovered read of heavy.hpp."""
    by_source = built.compiles()
    assert by_source.keys() == {"a.cpp", "b.cpp", "c.cpp"}
    heavy = "file:source:include/heavy.hpp"
    light = "file:source:include/light.hpp"
    reads = {(str(header), str(compile_)) for header, compile_, _ in built.rows(_READS)}
    assert {read for read in reads if read[0] in (heavy, light)} == {
        (heavy, by_source["a.cpp"]),
        (light, by_source["a.cpp"]),
        (heavy, by_source["b.cpp"]),
        (light, by_source["c.cpp"]),
    }
