"""`longpole capture`, the callback: from a CMake index to a stored run."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from longpole import dump
from longpole.cli import main
from longpole.cmake import fileapi
from longpole.jsonfields import Fields
from longpole.store import Store
from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CMakeProject, InstrumentationQuery, instrumentation_options
from tests.support.plugins import install_plugin, plugin_source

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


def _target_names(store: Store, directory: Path) -> list[str] | None:
    """Names of the targets in the File API reply that applies to a dump, or None without one."""
    manifest = dump.read_manifest(directory)
    reply_dir = store.reply_for(directory.name, Path(manifest.build_dir))
    if reply_dir is None:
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
    assert built.stderr.rstrip().endswith("snippets (longpole analyze)")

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
    expected_minor = {3: 0, 4: 1, 5: 2}[cmake_version_of(cmake_binary)[1]]
    assert index.version.minor == expected_minor
    assert _target_names(store, dump_dir) == ["a", "b", "c"], "borrowed from the postGenerate run"
    assert manifest.environment.generator == "Ninja"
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
    assert _target_names(store, half) is None, "no configure was recorded before this build"

    project.configure()
    project.build()
    assert _target_names(store, store.resolve("latest")) is not None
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
    manifest = dump.read_manifest(directory)
    assert [(plugin.id, plugin.status) for plugin in manifest.plugins] == [("core.cmake", "ok")]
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
    assert dump.read_manifest(directory).plugins[0].warnings == ()


def test_a_ctest_that_fails_is_a_warning_and_leaves_no_listing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a usable ctest the capture is still ok; the manifest says what is missing."""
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
    assert (
        "WARNING: core.cmake: tests not listed: ctest --show-only failed" in capsys.readouterr().err
    )

    store = Store(store_dir)
    (summary,) = store.summaries()
    directory = store.captures_dir / summary.capture_id
    (plugin,) = dump.read_manifest(directory).plugins
    assert plugin.status == "ok"
    assert plugin.warnings[0].startswith("tests not listed: ctest --show-only failed")
    assert not (directory / "raw" / "core.cmake" / "ctest.json").exists()


def _stored_index(
    tmp_path: Path,
    *,
    hook: str = "postGenerate",
    snippet: str = "generate-1.json",
    exists: bool = True,
) -> Path:
    """A one-snippet index in a made-up data directory; the snippet file may be left out."""
    data = tmp_path / "data"
    data.mkdir()
    if exists:
        (data / snippet).write_text("{}", encoding="utf-8")
    index = data / "index-1.json"
    index.write_text(
        json.dumps(
            {
                "version": {"major": 1, "minor": 2},
                "buildDir": str(tmp_path / "build"),
                "dataDir": str(data),
                "hook": hook,
                "snippets": [snippet],
            }
        ),
        encoding="utf-8",
    )
    return index


def test_masks_that_select_no_plugin_store_nothing_and_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--plugins -core.*` leaves nothing to run: exit 1, no store, and the message says why."""
    index = _stored_index(tmp_path)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=-core.*"]) == 1
    assert "selects no capture plugin" in capsys.readouterr().err
    assert not store_dir.exists()


def test_a_mask_for_an_unknown_plugin_is_not_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A callback written for a later longpole still records with the plugins this one has."""
    index = _stored_index(tmp_path)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=core.*,clang"]) == 0
    assert "matches no capture plugin" not in capsys.readouterr().err
    (summary,) = Store(store_dir).summaries()
    manifest = dump.read_manifest(Store(store_dir).captures_dir / summary.capture_id)
    assert [plugin.id for plugin in manifest.plugins] == ["core.cmake"]


def test_an_installed_plugin_writes_its_own_raw_directory_after_the_one_it_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manifest lists core.cmake first because acme.probe requires it."""
    install_plugin(
        tmp_path / "site",
        monkeypatch,
        plugin_id="acme.probe",
        source=plugin_source("acme.probe", requires=("core.cmake",)),
    )
    index = _stored_index(tmp_path)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=core.*,acme.*"]) == 0
    (summary,) = Store(store_dir).summaries()
    directory = Store(store_dir).captures_dir / summary.capture_id
    assert [(p.id, p.status) for p in dump.read_manifest(directory).plugins] == [
        ("core.cmake", "ok"),
        ("acme.probe", "ok"),
    ]
    assert (directory / "raw" / "acme.probe" / "probe.txt").read_text() == "probe"


def test_an_installed_plugin_that_raises_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 1 and the capture is stored; core.cmake still says ok."""
    source = plugin_source("acme.probe").replace(
        '(ctx.raw_dir / "probe.txt").write_text("probe", encoding="utf-8")',
        'raise RuntimeError("probe broke")',
    )
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=source)
    index = _stored_index(tmp_path)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=core.*,acme.*"]) == 1
    assert "acme.probe failed" in capsys.readouterr().err
    (summary,) = Store(store_dir).summaries()
    directory = Store(store_dir).captures_dir / summary.capture_id
    plugins = {p.id: p for p in dump.read_manifest(directory).plugins}
    assert plugins["core.cmake"].status == "ok"
    assert plugins["acme.probe"].status == "failed"
    assert plugins["acme.probe"].message == "RuntimeError: probe broke"


def test_an_installed_plugin_that_returns_no_warnings_tuple_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hook returning None is a failed plugin; the capture and core.cmake are fine."""
    source = plugin_source("acme.probe").replace("return ()", "return None")
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=source)
    index = _stored_index(tmp_path)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=core.*,acme.*"]) == 1
    (summary,) = Store(store_dir).summaries()
    directory = Store(store_dir).captures_dir / summary.capture_id
    plugins = {p.id: p for p in dump.read_manifest(directory).plugins}
    assert plugins["core.cmake"].status == "ok"
    assert plugins["acme.probe"].status == "failed"
    assert plugins["acme.probe"].message is not None
    assert "not a tuple of warnings" in plugins["acme.probe"].message


def test_a_plugin_that_needs_a_failed_one_is_skipped_and_the_capture_still_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing snippet fails core.cmake; the plugin that requires it never runs."""
    install_plugin(
        tmp_path / "site",
        monkeypatch,
        plugin_id="acme.probe",
        source=plugin_source("acme.probe", requires=("core.cmake",)),
    )
    index = _stored_index(tmp_path, snippet="ghost-1.json", exists=False)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=core.*,acme.*"]) == 1
    assert "core.cmake failed, acme.probe skipped" in capsys.readouterr().err
    (summary,) = Store(store_dir).summaries()
    directory = Store(store_dir).captures_dir / summary.capture_id
    plugins = {p.id: p for p in dump.read_manifest(directory).plugins}
    assert plugins["acme.probe"].status == "skipped"
    assert plugins["acme.probe"].message == "needs core.cmake, which failed"
    assert not (directory / "raw" / "acme.probe").exists()


def test_a_selection_whose_plugins_lack_the_capture_hook_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Capture refuses it, and so does enable."""
    install_plugin(
        tmp_path / "site",
        monkeypatch,
        plugin_id="acme.later",
        source=plugin_source("acme.later", hook=False),
    )
    index = _stored_index(tmp_path)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir), "--plugins=acme.later"]) == 1
    assert "selects no capture plugin" in capsys.readouterr().err
    assert not store_dir.exists()
    build = tmp_path / "build"
    assert main(["enable", str(build), "--store", str(store_dir), "--plugins=acme.later"]) == 1
    assert "selects no capture plugin" in capsys.readouterr().err
    assert not build.exists()


@pytest.mark.cmake
@pytest.mark.slow
def test_enable_then_build_records_the_plugin_in_the_manifest(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """The real callback, written by `enable --plugins`, runs core.cmake and says so."""
    project = make_project("chain", tmp_path, cmake_binary)
    store_dir = tmp_path / "store"
    assert (
        main(
            ["enable", str(project.build_dir), "--store", str(store_dir), "--plugins=-none,core.*"]
        )
        == 0
    )
    project.configure()
    project.build()

    store = Store(store_dir)
    for summary in store.summaries():
        manifest = dump.read_manifest(store.captures_dir / summary.capture_id)
        assert [(p.id, p.status) for p in manifest.plugins] == [("core.cmake", "ok")]


def test_a_missing_snippet_fails_the_plugin_but_the_capture_is_stored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The callback exits 1 and names the file, yet the capture is listed with the failure."""
    index = _stored_index(tmp_path, hook="postCMakeBuild", snippet="ghost-1.json", exists=False)
    store_dir = tmp_path / "store"
    assert main(["capture", str(index), "--store", str(store_dir)]) == 1
    assert "core.cmake failed" in capsys.readouterr().err

    assert main(["captures", "--store", str(store_dir)]) == 0
    (summary,) = Store(store_dir).summaries()
    manifest = dump.read_manifest(Store(store_dir).captures_dir / summary.capture_id)
    (plugin,) = manifest.plugins
    assert plugin.id == "core.cmake"
    assert plugin.status == "failed"
    assert plugin.message is not None
    assert "ghost-1.json" in plugin.message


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
