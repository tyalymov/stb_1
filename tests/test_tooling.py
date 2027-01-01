"""ctest and a build tree's cache answer the questions longpole asks them."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import pytest

from longpole.cmake.tooling import (
    CacheInfo,
    ctest_show_only,
    read_cache,
)
from longpole.errors import CMakeToolError
from tests.conftest import make_project


def test_missing_cache_reads_as_nothing(tmp_path: Path) -> None:
    assert read_cache(tmp_path) == CacheInfo(
        generator=None,
        ctest_command=None,
        cmake_version=None,
        source_dir=None,
        build_type=None,
        multi_config=False,
    )


def test_cache_entries_are_parsed(tmp_path: Path) -> None:
    (tmp_path / "CMakeCache.txt").write_text(
        "\n".join(
            [
                "# This is the CMakeCache file.",
                "CMAKE_BUILD_TYPE:STRING=Release",
                "CMAKE_CACHE_MAJOR_VERSION:INTERNAL=4",
                "CMAKE_CACHE_MINOR_VERSION:INTERNAL=4",
                "CMAKE_CACHE_PATCH_VERSION:INTERNAL=5",
                "CMAKE_COMMAND:INTERNAL=/opt/cmake/bin/cmake",
                "CMAKE_CTEST_COMMAND:INTERNAL=/opt/cmake/bin/ctest",
                "CMAKE_GENERATOR:INTERNAL=Unix Makefiles",
                "CMAKE_HOME_DIRECTORY:INTERNAL=/src/project",
            ]
        ),
        encoding="utf-8",
    )
    assert read_cache(tmp_path) == CacheInfo(
        generator="Unix Makefiles",
        ctest_command=Path("/opt/cmake/bin/ctest"),
        cmake_version="4.4.5",
        source_dir="/src/project",
        build_type="Release",
        multi_config=False,
    )


@pytest.mark.parametrize(
    ("generator", "build_type", "multi_config"),
    [("Ninja", "Release", False), ("Ninja Multi-Config", None, True)],
)
def test_the_generator_decides_whether_the_build_type_counts(
    tmp_path: Path, generator: str, build_type: str | None, multi_config: bool
) -> None:
    (tmp_path / "CMakeCache.txt").write_text(
        "CMAKE_BUILD_TYPE:STRING=Release\n"
        "CMAKE_CONFIGURATION_TYPES:STRING=Debug;Release\n"
        f"CMAKE_GENERATOR:INTERNAL={generator}\n",
        encoding="utf-8",
    )
    cache = read_cache(tmp_path)
    assert (cache.build_type, cache.multi_config) == (build_type, multi_config)


@pytest.mark.cmake
def test_real_cache_names_the_ctest_of_the_configuring_cmake(
    tmp_path: Path, cmake_binary: Path, cmake_version: tuple[int, int, int]
) -> None:
    project = make_project("chain", tmp_path, cmake_binary)
    project.configure()
    cache = read_cache(project.build_dir)
    assert cache.generator == "Ninja"
    assert cache.ctest_command is not None
    assert cache.ctest_command.resolve() == project.ctest.resolve()
    assert cache.cmake_version == ".".join(map(str, cmake_version))


@pytest.mark.cmake
def test_ctest_show_only_lists_a_copy_and_names_the_build_tree(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """A dead link in ``.cmake`` and in the store would fail a copy that walked them."""
    build = tmp_path / "build"
    for skipped in (build / ".cmake", build / "store"):
        skipped.mkdir(parents=True)
        (skipped / "CTestTestfile.cmake").symlink_to("nowhere")
    (build / "CTestTestfile.cmake").write_text(
        'add_test(top "/usr/bin/true")\nsubdirs("sub" ".tests" "Testing")\n', encoding="utf-8"
    )
    for name in ("sub", ".tests", "Testing"):
        (build / name).mkdir()
        (build / name / "CTestTestfile.cmake").write_text(
            f'add_test(in_{name} "/usr/bin/true")\n', encoding="utf-8"
        )

    listing = json.loads(
        ctest_show_only(cmake_binary.with_name("ctest"), build, store_dir=build / "store")
    )

    directories = {
        test["name"]: next(
            prop["value"] for prop in test["properties"] if prop["name"] == "WORKING_DIRECTORY"
        )
        for test in listing["tests"]
    }
    assert directories == {
        "top": str(build),
        "in_sub": str(build / "sub"),
        "in_.tests": str(build / ".tests"),
        "in_Testing": str(build / "Testing"),
    }


def test_a_temporary_directory_that_cannot_be_made_is_a_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "gone"))
    with pytest.raises(CMakeToolError, match=re.escape(str(tmp_path / "gone"))):
        ctest_show_only(tmp_path / "ctest", tmp_path, store_dir=tmp_path / "store")


def test_ctest_show_only_that_prints_no_json_is_a_tool_error(tmp_path: Path) -> None:
    """The answer is parsed to rewrite paths, so text that is not JSON is reported as such."""
    fake = tmp_path / "ctest"
    fake.write_text("#!/bin/sh\necho not json\n", encoding="utf-8")
    fake.chmod(0o755)
    message = f"{fake} --show-only=json-v1 did not print JSON"
    with pytest.raises(CMakeToolError, match=re.escape(message)):
        ctest_show_only(fake, tmp_path, store_dir=tmp_path / "store")


def test_ctest_show_only_reports_a_ctest_that_cannot_run(tmp_path: Path) -> None:
    """A missing ctest is a CMakeToolError, which capture turns into a warning."""
    missing = tmp_path / "no-ctest"
    with pytest.raises(CMakeToolError, match=re.escape(f"cannot run {missing}")):
        ctest_show_only(missing, tmp_path, store_dir=tmp_path / "store")
