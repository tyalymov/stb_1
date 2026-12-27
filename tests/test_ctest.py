"""Test definitions come out of ctest's JSON listing.

The module is imported whole: pytest would collect ``tests_from_listing`` as a test.
"""

from __future__ import annotations

import json

import pytest

from longpole.cmake import ctest
from longpole.cmake.tooling import ctest_show_only
from longpole.errors import CMakeToolError
from longpole.jsonfields import Json
from longpole.paths import PathRoots, RootedPath
from longpole.run import Frame
from tests.support.cmake import CMakeProject

ROOTS = PathRoots.of(build_dir="/w/build", source_dir="/w/src")


def _listing() -> Json:
    """Two tests: one that runs a built program, one with no command and a relative directory."""
    return {
        "kind": "ctestInfo",
        "backtraceGraph": {
            "files": ["/w/src/CMakeLists.txt"],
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
                "command": ["/w/build/hello", "--fast"],
                "backtrace": 1,
                "properties": [
                    {"name": "WORKING_DIRECTORY", "value": "/w/build"},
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
    runs, _ = ctest.tests_from_listing(_listing(), ROOTS, build_dir="/w/build")
    assert runs.name == "runs"
    assert runs.config == "Debug"
    assert runs.argv == ("/w/build/hello", "--fast")
    assert runs.program == RootedPath(root="build", path="hello")
    assert runs.working_dir == RootedPath(root="build", path=".")
    assert runs.defined_at == (
        Frame(file=RootedPath(root="source", path="CMakeLists.txt"), line=7, command="add_test"),
    )
    assert runs.properties == {"WORKING_DIRECTORY": "/w/build", "ENVIRONMENT": ["A=1"]}


def test_a_test_without_a_command_has_no_argv_and_a_relative_directory_is_under_the_build() -> None:
    """Missing pieces are None, not guesses."""
    _, bare = ctest.tests_from_listing(_listing(), ROOTS, build_dir="/w/build")
    assert bare.argv is None
    assert bare.program is None
    assert bare.config is None
    assert bare.working_dir == RootedPath(root="build", path="sub")


def test_a_listing_with_no_tests_is_empty() -> None:
    """A project that never called enable_testing lists nothing."""
    assert ctest.tests_from_listing({"tests": []}, ROOTS, build_dir="/w/build") == ()


def test_a_broken_listing_is_a_tool_error() -> None:
    """The message says it came from the ctest listing."""
    with pytest.raises(CMakeToolError, match="ctest listing"):
        ctest.tests_from_listing({"tests": [{"command": []}]}, ROOTS, build_dir="/w/build")


@pytest.mark.cmake
def test_the_real_listing_of_the_with_tests_project(with_tests: CMakeProject) -> None:
    """Four tests, defined on lines 9 to 12 of the project's CMakeLists.txt."""
    with_tests.configure()
    listing = ctest_show_only(
        with_tests.ctest, with_tests.build_dir, store_dir=with_tests.build_dir / ".longpole"
    )
    document = json.loads(listing)
    roots = PathRoots.of(build_dir=str(with_tests.build_dir), source_dir=str(with_tests.source_dir))
    tests = ctest.tests_from_listing(document, roots, build_dir=str(with_tests.build_dir))
    assert [test.name for test in tests] == ["fast", "medium", "slow", "failing"]
    top = RootedPath(root="source", path="CMakeLists.txt")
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
