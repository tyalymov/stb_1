"""`longpole enable` writes the query CMake needs and nothing more."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.cmake import fileapi, tooling
from longpole.commands import enable
from longpole.model import DataVersion
from longpole.store import Store
from tests.conftest import make_project
from tests.support.cmake import CMakeProject
from tests.support.text import normalize

CAPTURE_HOOKS = [
    "postGenerate",
    "postCMakeBuild",
    "postCMakeInstall",
    "postCMakeWorkflow",
    "postCTest",
]
"""The hooks `enable` asks for."""


BASE_OPTIONS = ["staticSystemInformation", "dynamicSystemInformation", "trace"]


def _query(build: Path) -> dict[str, object]:
    """The query file `enable` wrote into the tree."""
    path = enable.query_location(build)
    document: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return document


@pytest.mark.parametrize(
    ("minor", "expected"),
    [
        (0, BASE_OPTIONS),
        (1, [*BASE_OPTIONS, "captureOutput", "compileTrace"]),
        (2, [*BASE_OPTIONS, "captureOutput", "compileTrace", "processMetrics"]),
    ],
)
def test_query_asks_for_every_option_the_data_version_accepts(
    minor: int, expected: list[str]
) -> None:
    """An option CMake does not know fails the configure, so the list follows the minor."""
    assert enable.query_options(DataVersion(major=1, minor=minor)) == expected


def test_query_document_carries_version_hooks_callback_and_options() -> None:
    """The document is the requested minor, the hooks, the callback and that minor's options."""
    old = enable.query_document(DataVersion(major=1, minor=0), "longpole capture")
    new = enable.query_document(DataVersion(major=1, minor=2), "longpole capture")
    assert old["version"] == {"major": 1, "minor": 0}
    assert old["options"] == BASE_OPTIONS
    assert new["options"] == enable.query_options(DataVersion(major=1, minor=2))
    assert old["callbacks"] == ["longpole capture"]
    # every post-hook of cmake and ctest; not the generator's own preBuild/postBuild
    assert old["hooks"] == new["hooks"] == CAPTURE_HOOKS


def test_labels_and_store_go_into_the_callback() -> None:
    """The callback gets nothing from the enabling shell, so labels and the store ride along."""
    command = enable.callback_command(store=Path("/opt/runs/my store"), labels=("nightly", "ci:42"))
    # A command line: spaces split the arguments, so they are compared exactly.
    assert command == (
        'longpole capture --store "/opt/runs/my store" --label "nightly" --label "ci:42"'
    )


@pytest.mark.parametrize("bad", ['"', "\\"], ids=["quote", "backslash"])
@pytest.mark.parametrize("where", ["--label", "--store"])
def test_a_quote_or_backslash_in_a_label_or_the_store_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str, bad: str
) -> None:
    """A quote ends the callback's quoting early and CMake drops a backslash, so enable refuses."""
    build = tmp_path / "build"
    store = str(tmp_path / "s")
    arguments = (
        ["--store", store, "--label", f"a{bad}b"] if where == "--label" else ["--store", f"x{bad}y"]
    )
    assert main(["enable", str(build), *arguments]) == 1
    err = normalize(capsys.readouterr().err)
    assert "a quote or a backslash cannot go into the callback" in err
    assert not build.exists()


@pytest.mark.cmake
def test_enable_writes_the_query_and_the_file_api_request(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Enabling a tree leaves exactly the files CMake and longpole need, with the right minor."""
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0

    document = _query(build)
    expected = tooling.describe(cmake_on_path).data_version
    assert expected is not None
    assert document["version"] == {"major": 1, "minor": expected.minor}
    assert document["hooks"] == CAPTURE_HOOKS
    assert document["callbacks"] == [enable.callback_command(store=tmp_path / "store")]
    assert fileapi.query_path(build).is_file()

    assert f"enabled: {enable.query_location(build)}" in normalize(capsys.readouterr().out)


@pytest.mark.cmake
def test_enable_is_idempotent_and_json_reports_the_same_paths(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second enable rewrites identical content; --json carries the paths as strings."""
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    first = enable.query_location(build).read_bytes()
    capsys.readouterr()

    store = str(tmp_path / "store")
    assert main(["enable", str(build), "--store", store, "--output-format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert Path(report["query"]).read_bytes() == first
    assert report["file_api_query"] == str(fileapi.query_path(build))


@pytest.mark.cmake
def test_disable_deletes_the_queries_but_keeps_the_store(
    tmp_path: Path, cmake_on_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`disable` undoes `enable` except for the store, which may already hold runs."""
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    assert main(["disable", str(build)]) == 0
    query = enable.query_location(build)
    assert not query.exists()
    assert not fileapi.query_path(build).exists()
    assert f"removed {query}" in normalize(capsys.readouterr().out)

    assert main(["disable", str(build)]) == 0
    assert f"nothing to remove: {query}" in normalize(capsys.readouterr().out)


def _module_query(build: Path) -> None:
    """A generated query as the CMake module leaves it."""
    generated = build / ".cmake" / "instrumentation" / "v1" / "query" / "generated"
    generated.mkdir(parents=True)
    callback = "/x/longpole capture --module-protocol 1 --store /s"
    (generated / "abc.json").write_text(json.dumps({"callbacks": [callback]}), encoding="utf-8")


def test_enable_refuses_a_tree_the_module_records(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second callback would store every operation twice, so nothing is written."""
    build = tmp_path / "build"
    _module_query(build)
    assert main(["enable", str(build), "--store", str(tmp_path / "s")]) == 1
    assert f"CMake module records {build}" in normalize(capsys.readouterr().err)
    assert not enable.query_location(build).exists()


def test_disable_says_the_module_records_the_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No file of enable exists, so no 'removed'; the way out is -DLONGPOLE=OFF."""
    build = tmp_path / "build"
    _module_query(build)
    assert main(["disable", str(build)]) == 1
    captured = capsys.readouterr()
    assert "-DLONGPOLE=OFF" in normalize(captured.err)
    assert not captured.out.strip()


def test_other_generated_queries_are_not_the_module(tmp_path: Path) -> None:
    """A project's own cmake_instrumentation() query, or a broken file, is left alone."""
    build = tmp_path / "build"
    generated = build / ".cmake" / "instrumentation" / "v1" / "query" / "generated"
    generated.mkdir(parents=True)
    (generated / "own.json").write_text(json.dumps({"callbacks": ["tool a"]}), encoding="utf-8")
    (generated / "bad.json").write_text("{", encoding="utf-8")
    assert not enable.module_records(build)


@pytest.mark.cmake
@pytest.mark.slow
def test_enable_with_label_and_store_records_there_with_the_label(
    tmp_path: Path, cmake_on_path: Path
) -> None:
    """The store and the label given to enable reach every operation CMake records."""
    project = make_project("chain", tmp_path, cmake_on_path)
    store_dir = tmp_path / "my store"
    assert (
        main(["enable", str(project.build_dir), "--label", "nightly", "--store", str(store_dir)])
        == 0
    )
    project.configure()
    project.build()

    store = Store(store_dir)
    assert [op.kind for op in store.operations()] == ["configure", "build"]
    assert {store.manifest(op).labels for op in store.operations()} == {("nightly",)}


def test_missing_cmake_is_a_warning_not_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No cmake on PATH: the query is still written, for data version 1.0, with a warning."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    captured = capsys.readouterr()
    assert "WARNING: cannot run cmake" in normalize(captured.err)
    assert "enabled:" in normalize(captured.out)
    document = _query(build)
    assert document["version"] == {"major": 1, "minor": 0}
    assert document["options"] == BASE_OPTIONS


def _cmake_stub(directory: Path, version: tuple[int, int, int], data_minor: int | None) -> Path:
    """A ``cmake`` that only answers ``-E capabilities``; ``None`` leaves out the data version.

    4.3 and 4.4 do not report the data version, so a stub without it stands in for them.
    """
    major, minor, patch = version
    capabilities: dict[str, object] = {
        "version": {
            "string": f"{major}.{minor}.{patch}",
            "major": major,
            "minor": minor,
            "patch": patch,
        }
    }
    if data_minor is not None:
        capabilities["instrumentation"] = {"dataVersion": {"major": 1, "minor": data_minor}}
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "cmake"
    path.write_text(f"#!/bin/sh\necho '{json.dumps(capabilities)}'\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _first_on_path(cmake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put ``cmake`` first on PATH; the rest stays, so the callback still finds ``longpole``."""
    monkeypatch.setenv("PATH", f"{cmake.parent}{os.pathsep}{os.environ.get('PATH', '')}")


def _newer_cmake_first_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a 9.9.0 ``cmake`` that writes data version 1.99 first on PATH.

    Every real CMake ignores a query for minor 99 whole, so a query asked of this one records
    nothing.
    """
    _first_on_path(_cmake_stub(tmp_path / "newer", (9, 9, 0), data_minor=99), monkeypatch)


def _cache_naming(build: Path, cmake: Path) -> None:
    """A ``CMakeCache.txt`` that says ``cmake`` configured the tree, and nothing else."""
    build.mkdir(parents=True, exist_ok=True)
    (build / "CMakeCache.txt").write_text(f"CMAKE_COMMAND:INTERNAL={cmake}\n", encoding="utf-8")


def test_old_cmake_is_a_warning_not_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A CMake older than 4.3 records nothing; the query is written anyway and the user is told."""
    _first_on_path(_cmake_stub(tmp_path / "old", (3, 31, 9), data_minor=None), monkeypatch)
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    captured = capsys.readouterr()
    err = normalize(captured.err)
    assert "WARNING:" in err and "3.31.9, older than 4.3" in err
    assert "enabled:" in normalize(captured.out)
    assert _query(build)["version"] == {"major": 1, "minor": 0}


def test_a_configured_tree_is_asked_of_the_cmake_in_its_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tree configured with 4.3 gets a 1.0 query even when a newer cmake is first on PATH."""
    _newer_cmake_first_on_path(tmp_path, monkeypatch)
    build = tmp_path / "build"
    _cache_naming(build, _cmake_stub(tmp_path / "old", (4, 3, 4), data_minor=None))
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    assert "WARNING" not in capsys.readouterr().err
    document = _query(build)
    assert document["version"] == {"major": 1, "minor": 0}
    assert document["options"] == BASE_OPTIONS


def test_a_tree_not_configured_yet_is_asked_of_the_cmake_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no cache there is no other CMake to ask; the one on PATH most likely configures it."""
    _newer_cmake_first_on_path(tmp_path, monkeypatch)
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    assert _query(build)["version"] == {"major": 1, "minor": 99}


def test_a_cache_that_names_no_cmake_is_asked_of_the_cmake_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache without ``CMAKE_COMMAND`` says nothing about the CMake, so PATH decides."""
    _newer_cmake_first_on_path(tmp_path, monkeypatch)
    build = tmp_path / "build"
    build.mkdir()
    (build / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    assert _query(build)["version"] == {"major": 1, "minor": 99}


def test_a_cache_naming_a_cmake_that_is_gone_is_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The query falls back to 1.0, which every CMake from 4.3 reads, not to the cmake on PATH."""
    _newer_cmake_first_on_path(tmp_path, monkeypatch)
    build = tmp_path / "build"
    gone = tmp_path / "gone" / "cmake"
    _cache_naming(build, gone)
    assert main(["enable", str(build), "--store", str(tmp_path / "store")]) == 0
    assert f"WARNING: cannot run {gone}" in normalize(capsys.readouterr().err)
    document = _query(build)
    assert document["version"] == {"major": 1, "minor": 0}
    assert document["options"] == BASE_OPTIONS


@pytest.mark.cmake
@pytest.mark.slow
def test_enable_asks_the_cmake_that_configured_the_tree(
    with_tests: CMakeProject,
    cmake_binary: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The query fits the session CMake that configured the tree, so its next configure records.

    The cmake first on PATH writes a minor no real CMake knows; a query asked of it would
    record nothing.
    """
    with_tests.configure()
    _newer_cmake_first_on_path(tmp_path, monkeypatch)
    store = tmp_path / "store"
    assert main(["enable", str(with_tests.build_dir), "--store", str(store)]) == 0

    # describe, not data_version_for_line: CMake 4.5 and later report the minor themselves.
    expected = tooling.describe(cmake_binary).data_version
    assert expected is not None
    document = _query(with_tests.build_dir)
    assert document["version"] == {"major": 1, "minor": expected.minor}
    assert document["options"] == enable.query_options(expected)

    with_tests.configure()
    assert [op.kind for op in Store(store).operations()] == ["configure"]
