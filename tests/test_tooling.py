"""The cmake binary and a build tree's cache answer the questions longpole asks them."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from longpole.cmake.tooling import (
    CacheInfo,
    ctest_show_only,
    read_cache,
)
from longpole.errors import CMakeToolError
from tests.conftest import BuiltChain


def test_missing_cache_reads_as_nothing(tmp_path: Path) -> None:
    """A tree that was never configured has no cache; that is not an error."""
    assert read_cache(tmp_path) == CacheInfo(
        generator=None,
        ctest_command=None,
        source_dir=None,
        cmake_version=None,
    )


def test_cache_entries_are_parsed(tmp_path: Path) -> None:
    """Only INTERNAL entries are read, and only the ones we care about."""
    (tmp_path / "CMakeCache.txt").write_text(
        "\n".join(
            [
                "# This is the CMakeCache file.",
                "CMAKE_BUILD_TYPE:STRING=",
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
        source_dir=Path("/src/project"),
        cmake_version="4.4.5",
    )


@pytest.mark.cmake
@pytest.mark.slow
def test_real_cache_names_the_ctest_of_the_configuring_cmake(built_chain: BuiltChain) -> None:
    """The cache of a tree built by a pinned CMake names the ctest of that release."""
    cache = read_cache(built_chain.project.build_dir)
    assert cache.generator == "Ninja"
    assert cache.ctest_command is not None
    assert cache.ctest_command.resolve() == built_chain.project.ctest.resolve()
    assert cache.source_dir is not None
    assert cache.source_dir.resolve() == built_chain.project.source_dir.resolve()
    assert cache.cmake_version == ".".join(map(str, built_chain.version))


@pytest.mark.cmake
def test_ctest_show_only_lists_a_copy_and_names_the_build_tree(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Tests from nested test files are listed, with their working directories in the real tree."""
    build = tmp_path / "build"
    (build / "sub").mkdir(parents=True)
    (build / "CMakeFiles" / "x").mkdir(parents=True)
    (build / ".cmake").mkdir()
    (build / ".longpole" / "x").mkdir(parents=True)
    (build / ".longpole" / "x" / "CTestTestfile.cmake").write_text(
        'add_test(in_store "/usr/bin/true")\n', encoding="utf-8"
    )
    (build / "CTestTestfile.cmake").write_text(
        'add_test(top "/usr/bin/true")\nsubdirs("sub")\n', encoding="utf-8"
    )
    (build / "sub" / "CTestTestfile.cmake").write_text(
        'add_test(nested "/usr/bin/true")\n', encoding="utf-8"
    )
    (build / "CMakeFiles" / "x" / "CTestTestfile.cmake").write_text(
        'add_test(hidden "/usr/bin/true")\n', encoding="utf-8"
    )

    listing = json.loads(ctest_show_only(cmake_binary.with_name("ctest"), build))

    directories = {
        test["name"]: next(
            prop["value"] for prop in test["properties"] if prop["name"] == "WORKING_DIRECTORY"
        )
        for test in listing["tests"]
    }
    assert directories == {"top": str(build), "nested": str(build / "sub")}


def test_ctest_show_only_that_prints_no_json_is_a_tool_error(tmp_path: Path) -> None:
    """The answer is parsed to rewrite paths, so text that is not JSON is reported as such."""
    fake = tmp_path / "ctest"
    fake.write_text("#!/bin/sh\necho not json\n", encoding="utf-8")
    fake.chmod(0o755)
    message = f"{fake} --show-only=json-v1 did not print JSON"
    with pytest.raises(CMakeToolError, match=re.escape(message)):
        ctest_show_only(fake, tmp_path)


def test_ctest_show_only_reports_a_ctest_that_cannot_run(tmp_path: Path) -> None:
    """A missing ctest is a CMakeToolError, which the plugin turns into a warning."""
    missing = tmp_path / "no-ctest"
    with pytest.raises(CMakeToolError, match=re.escape(f"cannot run {missing}")):
        ctest_show_only(missing, tmp_path)
