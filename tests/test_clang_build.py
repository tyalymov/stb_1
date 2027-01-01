"""The clang_headers test project, built by Clang and reported with the clang plugin.

The e2e queries pin which headers each compile reads. These tests check what
the e2e files cannot: the times in ``ext.clang``, and what the default
granularity leaves out.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from longpole.cli import main
from tests.conftest import make_project
from tests.support.cmake import CMakeProject, recording_options
from tests.support.database import rows
from tests.support.tools import require_tool

pytestmark = pytest.mark.cmake

_READS = """
SELECT source.key, x.data
FROM edges e
JOIN edge_reads r ON r.edge_id = e.id AND r.kind = 'discovered'
JOIN nodes source ON source.id = e.source_id
JOIN plugins p ON p.id = e.plugin_id AND p.name = 'clang'
JOIN ext x ON x.edge_id = e.id AND x.plugin_id = p.id
"""


def _reads(report: Path, name: str) -> list[dict[str, Any]]:
    """The ``ext.clang`` of each discovered read of the header whose key ends with ``name``."""
    return [
        json.loads(str(data)) for header, data in rows(report, _READS) if str(header).endswith(name)
    ]


def _build(
    tmp_path: Path,
    cmake_binary: Path,
    cmake_version: tuple[int, int, int],
    capsys: pytest.CaptureFixture[str],
    *,
    default_granularity: bool = False,
) -> Path:
    """Capture a build with ``-ftime-trace``, then report it with ``clang``."""
    if cmake_version[:2] < (4, 4):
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
    code = main(["report", str(store), "--plugin=clang", "--output", str(report)])
    assert code == 0, capsys.readouterr().err
    return report


@pytest.fixture
def built(
    tmp_path: Path,
    cmake_binary: Path,
    cmake_version: tuple[int, int, int],
    capsys: pytest.CaptureFixture[str],
) -> Path:
    """The test project at granularity 0, as it sets itself."""
    return _build(tmp_path, cmake_binary, cmake_version, capsys)


def test_the_default_granularity_keeps_fewer_edges_and_the_plugin_still_works(
    built: Path, tmp_path_factory: pytest.TempPathFactory, cmake_binary: Path,
    cmake_version: tuple[int, int, int], capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """Short includes are dropped at 500 us, but heavy.hpp stays in both compiles."""
    coarse = _build(
        tmp_path_factory.mktemp("coarse"),
        cmake_binary,
        cmake_version,
        capsys,
        default_granularity=True,
    )
    assert len(rows(coarse, _READS)) < len(rows(built, _READS))
    assert len(_reads(coarse, "include/heavy.hpp")) == 2
    assert rows(coarse, "SELECT status FROM plugins WHERE name = 'clang'") == [("ok",)]


def test_the_heavy_header_costs_more(built: Path) -> None:
    heavy, light = _reads(built, "include/heavy.hpp"), _reads(built, "include/light.hpp")
    assert sum(read["us"] for read in heavy) > sum(read["us"] for read in light)
