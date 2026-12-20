"""`longpole capture`, the callback, and the copy it makes of what CMake wrote for an index."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from longpole import capture, dump
from longpole.cli import main
from longpole.cmake import fileapi
from longpole.jsonfields import Fields
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject, InstrumentationQuery, instrumentation_options

CHAIN_BUILD_ROLES = {"custom": 3, "compile": 3, "link": 3, "cmakeBuild": 1}


def _instrument(project: CMakeProject, store: Path, *hooks: str, label: str | None = None) -> None:
    """Point a fixture project at the real callback and at a store of the test's own."""
    callback = f'{sys.executable} -m longpole capture --store "{store}"'
    if label is not None:
        callback += f" --label {label}"
    project.write_query(
        InstrumentationQuery(
            hooks=hooks,
            callbacks=(callback,),
            options=instrumentation_options(cmake_version_of(project.cmake)),
        )
    )


def _newest(store: Store, hook: str) -> Path:
    """The dump directory of the newest capture of a hook."""
    summary = [s for s in store.summaries() if s.hook == hook][-1]
    return store.resolve(summary.capture_id)


def _snippet_roles(directory: Path) -> list[str]:
    """The role of every snippet the dump's index lists, read from the raw files."""
    return [
        json.loads(path.read_text("utf-8"))["role"]
        for path in dump.read_index(directory).snippet_paths
    ]


def _roles(store: Store, hook: str) -> dict[str, int]:
    """Count snippets per role in the newest capture of a hook."""
    counts: dict[str, int] = {}
    for role in _snippet_roles(_newest(store, hook)):
        counts[role] = counts.get(role, 0) + 1
    return counts


def _target_names(directory: Path) -> list[str] | None:
    """Names of the targets in the File API reply a dump holds, or None without one."""
    reply_dir = dump.reply_dir(directory)
    if not reply_dir.is_dir():
        return None
    reply = fileapi.read_reply(reply_dir)
    assert reply is not None
    (configuration,) = Fields(reply.codemodel).objects("configurations")
    return sorted(target.string("name") for target in configuration.objects("targets"))


@pytest.mark.cmake
@pytest.mark.slow
def test_each_hook_becomes_a_run_with_graph_environment_and_labels(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Configure, build and ctest each leave one run; the build run carries everything."""
    project = make_project("chain", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postGenerate", "postCMakeBuild", "postCTest", label="nightly")
    fileapi.write_query(project.build_dir)
    project.configure()
    built = project.build()
    project.run_ctest()
    assert "longpole: postCMakeBuild recorded as " in built.stderr
    assert built.stderr.rstrip().endswith("snippets (longpole assemble)")

    store = Store(store_dir)
    assert [summary.hook for summary in store.summaries()] == [
        "postGenerate",
        "postCMakeBuild",
        "postCTest",
    ]
    assert _roles(store, "postGenerate") == {"configure": 1, "generate": 1}
    assert _roles(store, "postCMakeBuild") == CHAIN_BUILD_ROLES
    assert _roles(store, "postCTest") == {"ctest": 1}

    dump_dir = _newest(store, "postCMakeBuild")
    manifest = dump.read_manifest(dump_dir)
    assert manifest.labels == ("nightly",)
    assert dump.read_manifest(store.resolve("label:nightly")).hook == "postCTest", (
        "label: picks the newest"
    )
    assert manifest.build_dir == str(project.build_dir.resolve())
    index = dump.read_index(dump_dir)
    cmake_version = cmake_version_of(cmake_binary)
    expected_minor = {3: 0, 4: 1, 5: 2}[cmake_version[1]]
    assert index.version.minor == expected_minor
    assert _target_names(_newest(store, "postGenerate")) == ["a", "b", "c"]
    assert _target_names(dump_dir) is None, "only a configure copies the reply"
    assert manifest.environment.generator == "Ninja"
    assert manifest.environment.cmake_version == ".".join(map(str, cmake_version))
    assert index.system is not None

    raw = dump_dir / "raw" / "core.cmake"
    assert (raw / "index.json").is_file()
    assert len(list((raw / "data").glob("*.json"))) == sum(CHAIN_BUILD_ROLES.values())
    assert not (raw / "fileapi").exists(), "only a configure copies the reply"
    configure_dir = _newest(store, "postGenerate")
    assert (configure_dir / "raw" / "core.cmake" / "fileapi").is_dir()
    assert list((configure_dir / "raw" / "core.cmake" / "data" / "content").glob("cmake-*.json"))


@pytest.mark.cmake
@pytest.mark.slow
def test_workflow_records_the_steps_but_not_the_empty_workflow_index(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """`cmake --workflow` fires the per-step hooks; its own empty index records nothing."""
    project = make_project("workflow", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, *capture_hooks())
    project.workflow("all")

    hooks = [summary.hook for summary in Store(store_dir).summaries()]
    assert hooks == ["postGenerate", "postCMakeBuild", "postCTest"]


def capture_hooks() -> tuple[str, ...]:
    """Every hook `enable` requests, so the workflow test sees the same set."""
    return ("postGenerate", "postCMakeBuild", "postCMakeInstall", "postCMakeWorkflow", "postCTest")


@pytest.mark.cmake
@pytest.mark.slow
def test_tree_generated_before_the_query_records_only_the_wrapper_until_reconfigured(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """A late query records only cmakeBuild and no graph; the next configure makes it whole."""
    project = make_project("chain", tmp_path, cmake_binary)
    project.configure()
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postGenerate", "postCMakeBuild")
    fileapi.write_query(project.build_dir)
    project.build()

    store = Store(store_dir)
    half = store.resolve("latest")
    assert _snippet_roles(half) == ["cmakeBuild"]
    assert _target_names(half) is None

    project.configure()
    project.build()
    assert _target_names(_newest(store, "postGenerate")) is not None
    assert _roles(store, "postCMakeBuild") == CHAIN_BUILD_ROLES


def test_empty_index_records_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An index without snippets, as postCMakeWorkflow produces, leaves the store untouched."""
    index = tmp_path / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 2},
                "buildDir": str(tmp_path / "build"),
                "dataDir": str(tmp_path / "build" / ".cmake" / "instrumentation" / "v1" / "data"),
                "hook": "postCMakeWorkflow",
                "snippets": [],
            }
        ),
        encoding="utf-8",
    )
    assert main(["capture", str(index), "--store", str(tmp_path / "store")]) == 0
    assert not (tmp_path / "store").exists()
    assert capsys.readouterr().err.splitlines() == [
        "longpole: postCMakeWorkflow: empty index, nothing recorded"
    ]


def test_index_of_a_newer_data_version_is_stored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Data the vendored schema does not know is copied anyway and reads back."""
    build = tmp_path / "build"
    data = build / ".cmake" / "instrumentation" / "v1" / "data"
    data.mkdir(parents=True)
    snippet = data / "configure-1.json"
    snippet.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 3},
                "role": "configure",
                "command": "cmake -S . -B build",
                "workingDir": str(build),
                "result": 0,
                "timeStart": 1_700_000_000_000,
                "duration": 10,
                "fieldFromTheFuture": True,
            }
        ),
        encoding="utf-8",
    )
    index = data / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 3},
                "buildDir": str(build),
                "dataDir": str(data),
                "hook": "postGenerate",
                "snippets": [snippet.name],
            }
        ),
        encoding="utf-8",
    )
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 0
    assert "recorded as" in capsys.readouterr().err

    directory = Store(store_dir).resolve("latest")
    assert dump.read_index(directory).version.minor == 3
    assert _snippet_roles(directory) == ["configure"]


@pytest.mark.cmake
@pytest.mark.slow
def test_compile_traces_are_copied_when_the_project_asks_the_compiler_for_them(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """With -ftime-trace and compileTrace, each compile's trace file lands under data/."""
    if cmake_version_of(cmake_binary)[:2] < (4, 4):
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postCMakeBuild")
    configured = project.configure("-DCMAKE_C_FLAGS=-ftime-trace")
    if "Clang" not in configured.stdout:
        pytest.skip("-ftime-trace is a Clang flag")
    project.build()

    (summary,) = Store(store_dir).summaries()
    data = Store(store_dir).captures_dir / summary.capture_id / "raw" / "core.cmake" / "data"
    assert len(list((data / "compile-trace").glob("*.json"))) == 3


@pytest.mark.cmake
@pytest.mark.slow
def test_a_configure_stores_the_test_listing(tmp_path: Path, cmake_binary: Path) -> None:
    """The postGenerate capture of a project with tests holds ctest's listing for the tree."""
    project = make_project("with_tests", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    _instrument(project, store_dir, "postGenerate")
    project.configure()

    store = Store(store_dir)
    (summary,) = store.summaries()
    directory = store.captures_dir / summary.capture_id
    listing = json.loads((directory / "raw" / "core.cmake" / "ctest.json").read_text())
    tests = listing["tests"]
    assert sorted(test["name"] for test in tests) == ["failing", "fast", "medium", "slow"]
    build = str(project.build_dir.resolve())
    for test in tests:
        (working_dir,) = (
            p["value"] for p in test["properties"] if p["name"] == "WORKING_DIRECTORY"
        )
        assert working_dir == build
    assert dump.read_manifest(directory).warnings == ()


def test_a_ctest_that_fails_is_a_warning_and_leaves_no_listing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a usable ctest the capture is still stored; the manifest says what is missing."""
    build = tmp_path / "build"
    data = build / ".cmake" / "instrumentation" / "v1" / "data"
    data.mkdir(parents=True)
    failing = shutil.which("false")
    assert failing is not None
    (build / "CMakeCache.txt").write_text(f"CMAKE_CTEST_COMMAND:INTERNAL={failing}\n")
    (data / "generate-1.json").write_text("{}", encoding="utf-8")
    index = data / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 2},
                "buildDir": str(build),
                "dataDir": str(data),
                "hook": "postGenerate",
                "snippets": ["generate-1.json"],
            }
        ),
        encoding="utf-8",
    )
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 0
    assert "WARNING: tests not listed: ctest --show-only failed" in capsys.readouterr().err

    store = Store(store_dir)
    (summary,) = store.summaries()
    directory = store.captures_dir / summary.capture_id
    (warning,) = dump.read_manifest(directory).warnings
    assert warning.startswith("tests not listed: ctest --show-only failed")
    assert not (directory / "raw" / "core.cmake" / "ctest.json").exists()


def test_a_missing_snippet_stores_nothing_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The callback exits 1 and names the file; no half capture is left in the store."""
    data = tmp_path / "data"
    data.mkdir()
    index = data / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 2},
                "buildDir": str(tmp_path / "build"),
                "dataDir": str(data),
                "hook": "postCMakeBuild",
                "snippets": ["ghost-1.json"],
            }
        ),
        encoding="utf-8",
    )
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 1
    assert "ghost-1.json" in capsys.readouterr().err
    assert Store(store_dir).summaries() == []


@pytest.mark.cmake
@pytest.mark.slow
def test_build_tree_with_a_space_in_its_path_records_its_runs(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """CMake hands the index path to the callback intact even when the path has a space."""
    from tests.conftest import FIXTURES

    root = tmp_path / "with space"
    source = root / "src"
    shutil.copytree(FIXTURES / "chain", source)
    project = CMakeProject(
        source_dir=source,
        build_dir=root / "build dir",
        cmake=cmake_binary,
        generator="Ninja",
        capture_root=root / "capture",
    )
    store_dir = root / "store"
    _instrument(project, store_dir, "postCMakeBuild")
    project.configure()
    project.build()

    store = Store(store_dir)
    # Only the build hook is registered, so configure and generate land in its index too.
    assert _roles(store, "postCMakeBuild") == {**CHAIN_BUILD_ROLES, "configure": 1, "generate": 1}
    assert dump.read_manifest(_newest(store, "postCMakeBuild")).build_dir == str(
        project.build_dir.resolve()
    )


def _write(path: Path, document: object = None) -> None:
    """Write a JSON file, creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document if document is not None else {}), encoding="utf-8")


def test_every_referenced_file_is_mirrored_once_and_the_odd_ones_warn(tmp_path: Path) -> None:
    """Content and trace files keep their data-relative paths; bad references only warn."""
    data = tmp_path / "data"
    _write(data / "content" / "cmake-1.json")
    _write(data / "compile-trace" / "a.c-1.json")
    _write(data / "trace" / "trace-1.json")
    _write(data / "configure-1.json", {"cmakeContent": "content/cmake-1.json"})
    _write(data / "generate-1.json", {"cmakeContent": "content/cmake-1.json"})
    _write(
        data / "compile-1.json",
        {"traceFile": "compile-trace/a.c-1.json", "cmakeContent": None},
    )
    _write(data / "compile-2.json", {"traceFile": "compile-trace/gone-1.json"})
    _write(data / "compile-3.json", {"traceFile": "/etc/hostname"})
    _write(data / "compile-4.json", {"traceFile": "../outside.json"})
    _write(
        data / "index-1.json",
        {
            "snippets": [f"{stem}.json" for stem in sorted(p.stem for p in data.glob("*-?.json"))],
            "trace": "trace/trace-1.json",
        },
    )
    _write(tmp_path / "outside.json")

    raw = tmp_path / "raw"
    names = tuple(json.loads((data / "index-1.json").read_text())["snippets"])
    warnings = capture.copy_index(data / "index-1.json", data, raw, snippets=names)

    mirrored = sorted(
        str(path.relative_to(capture.data_dir(raw)))
        for path in capture.data_dir(raw).rglob("*.json")
    )
    assert mirrored == [
        "compile-1.json",
        "compile-2.json",
        "compile-3.json",
        "compile-4.json",
        "compile-trace/a.c-1.json",
        "configure-1.json",
        "content/cmake-1.json",
        "generate-1.json",
        "trace/trace-1.json",
    ]
    assert capture.index_path(raw).is_file()
    assert warnings == (
        "compile-trace/gone-1.json: referenced but missing, not copied",
        "/etc/hostname: not inside the data directory, not copied",
        "../outside.json: not inside the data directory, not copied",
    )
    assert not (tmp_path / "raw" / "outside.json").exists()


def test_a_snippet_name_outside_the_data_directory_is_refused(tmp_path: Path) -> None:
    """The index's own snippet list gets the same check as the files the snippets name."""
    data = tmp_path / "data"
    _write(tmp_path / "outside.json")
    for name in ("../outside.json", str(tmp_path / "outside.json")):
        _write(data / "index-1.json", {"snippets": [name]})
        with pytest.raises(ValueError, match="not inside the data directory"):
            capture.copy_index(data / "index-1.json", data, tmp_path / "raw", snippets=(name,))
    assert not (tmp_path / "raw" / "outside.json").exists()
