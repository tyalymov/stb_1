"""``longpole assemble`` turns the captures of one pass into a run."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.run import read_run
from longpole.store import Store
from tests.support.captures import sample_capture, sample_pass, write_capture, write_dump
from tests.support.plugins import install_plugin
from tests.support.schemas import schema_errors

STEPS = len(sample_capture().steps)


def _assemble(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, str, str]:
    code = main(["assemble", "--store", str(tmp_path), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_run_id_is_printed_and_the_run_matches_its_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stdout is the id; runs/<id>/run.json exists and obeys the published schema."""
    sample_pass(Store(tmp_path))
    code, out, err = _assemble(tmp_path, capsys)
    run_id = out.strip()
    assert code == 0
    assert (tmp_path / "runs" / run_id / "run.json").is_file()
    assert run_id in err
    document = json.loads((tmp_path / "runs" / run_id / "run.json").read_text())
    assert schema_errors(document) == []


def test_sessions_follow_the_pipeline_with_span_times_and_host(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One session per capture; time is the span of its commands; the index gives the host."""
    ids = sample_pass(Store(tmp_path), kinds=("test", "configure", "build"))
    _, out, _ = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert [s.kind for s in run.sessions] == ["configure", "build", "test"]
    assert [s.capture for s in run.sessions] == [ids["configure"], ids["build"], ids["test"]]
    build = run.sessions[1]
    starts = [c.start_ms for c in run.commands if c.session == "build"]
    ends = [c.start_ms + c.duration_ms for c in run.commands if c.session == "build"]
    assert build.start_ms == min(starts)
    assert build.start_ms + build.duration_ms == max(ends)
    assert build.environment.cmake_version == "4.5.0"
    assert build.host is not None
    assert build.host.os_name == "macOS"
    assert build.host.logical_cpus == 12


def test_one_command_per_snippet_with_session_ids(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command count equals the snippet count and ids are <session>:<n>."""
    sample_pass(Store(tmp_path))
    _, out, _ = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert len(run.commands) == 3 * STEPS
    build = [c.id for c in run.commands if c.session == "build"]
    assert build == [f"build:{n}" for n in range(STEPS)]


def test_labels_are_the_union_of_the_captures_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Labels of all selected captures end up on the run, first seen first."""
    store = Store(tmp_path)
    sample_pass(store, kinds=("configure",), labels=("sha:abc", "ci"))
    sample_pass(store, kinds=("build",), first_second=2, labels=("ci", "nightly"))
    _, out, _ = _assemble(tmp_path, capsys)
    assert read_run(tmp_path / "runs" / out.strip()).run.labels == ("sha:abc", "ci", "nightly")


def test_several_trees_exit_1_and_write_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refusal names the trees and leaves the store without a run."""
    store = Store(tmp_path)
    sample_pass(store, build_dir="/a/build", kinds=("build",))
    sample_pass(store, build_dir="/b/build", kinds=("build",), first_second=2)
    code, out, err = _assemble(tmp_path, capsys)
    assert code == 1
    assert out == ""
    assert "/a/build" in err
    assert "/b/build" in err
    assert not (tmp_path / "runs").exists()


def test_capture_picks_an_older_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--capture wins for its kind; the other kinds still come from the tree."""
    store = Store(tmp_path)
    ids = sample_pass(store, kinds=("configure", "build"))
    newer = sample_pass(store, kinds=("build",), first_second=9)
    _, out, _ = _assemble(tmp_path, capsys, "--capture", ids["build"])
    run = read_run(tmp_path / "runs" / out.strip())
    assert [s.capture for s in run.sessions] == [ids["configure"], ids["build"]]
    assert newer["build"] not in [s.capture for s in run.sessions]


def test_an_empty_store_gives_an_empty_run_with_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 0, no sessions, no build dir, and the warning is in the file and on stderr."""
    code, out, err = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert code == 0
    assert run.sessions == ()
    assert run.run.build_dir is None
    assert run.warnings == ("no capture to assemble",)
    assert "no capture to assemble" in err
    assert f"from no captures in {tmp_path};" in err


def test_plugins_record_core_cmake_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The plugin list holds what ran and how it ended."""
    sample_pass(Store(tmp_path))
    _, out, _ = _assemble(tmp_path, capsys)
    (status,) = read_run(tmp_path / "runs" / out.strip()).plugins
    assert (status.id, status.status) == ("core.cmake", "ok")


def test_warnings_reach_the_run_and_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repeated kind is a warning in run.json and on the log."""
    store = Store(tmp_path)
    sample_pass(store, kinds=("configure", "build"))
    sample_pass(store, kinds=("build",), first_second=9)
    _, out, err = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert any("2 build captures" in w for w in run.warnings)
    assert "2 build captures" in err


def test_source_dir_comes_from_the_configure_reply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The header keeps the source tree CMake reported; paths under it are rooted."""
    sample_pass(Store(tmp_path))
    _, out, _ = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert run.run.build_dir == "/work/project/build"
    assert run.run.source_dir == "/work/project"
    assert run.run.source_root == "/work/project"
    assert run.run.source_spellings == ("/work/project",)
    assert "/work/project/build" in run.run.build_spellings
    compile_command = next(c for c in run.commands if c.role == "compile")
    assert compile_command.source is not None
    assert compile_command.source.root == "build"


def test_a_workflow_capture_named_by_reference_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """--capture of a capture that is no session is refused with the hook named."""
    store = Store(tmp_path)
    sample_pass(store, kinds=("configure",))
    base = sample_capture(capture_id="20261201T000009.000Z-wfl001", build_dir="/work/project/build")
    write_capture(store, replace(base, manifest=replace(base.manifest, hook="postCMakeWorkflow")))
    with caplog.at_level(logging.ERROR):
        code, _, _ = _assemble(tmp_path, capsys, "--capture", "20261201T000009")
    assert code == 1
    assert "postCMakeWorkflow" in caplog.text


def test_a_capture_outside_the_store_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """A dump directory elsewhere could not be found from the run, so --capture refuses it."""
    store = Store(tmp_path / "store")
    sample_pass(store)
    elsewhere = write_dump(
        tmp_path / "elsewhere" / "20261201T000009.000Z-bld009",
        sample_capture(capture_id="20261201T000009.000Z-bld009"),
    )
    with caplog.at_level(logging.ERROR):
        code = main(["assemble", "--store", str(store.root), "--capture", str(elsewhere)])
    assert code == 1
    assert "must be in the store" in caplog.text
    assert not (store.root / "runs").exists()


def test_a_corrupt_snippet_fails_the_command_and_names_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The capture stays on disk for a fix; the error says which snippet is broken."""
    store = Store(tmp_path)
    ids = sample_pass(store, kinds=("configure", "build"))
    data = tmp_path / "captures" / ids["build"] / "raw" / "core.cmake" / "data"
    victim = sorted(data.glob("*.json"))[1]
    victim.write_text("{broken", encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        code, _, _ = _assemble(tmp_path, capsys)
    assert code == 1
    assert victim.name in caplog.text


def test_an_unreadable_reply_leaves_the_source_dir_unknown_and_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broken File API reply does not stop the run; the plugin that reads it fails alone."""
    store = Store(tmp_path)
    ids = sample_pass(store, kinds=("configure", "build"))
    reply = tmp_path / "captures" / ids["configure"] / "raw" / "core.cmake" / "fileapi"
    for target in reply.glob("codemodel-*.json"):
        target.write_text("{not json", encoding="utf-8")
    code, out, _ = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert code == 1
    assert run.run.source_dir is None
    assert any(w.startswith("source directory unknown") for w in run.warnings)


def test_the_run_carries_the_target_graph_of_the_configure_reply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nodes and edges come from the reply; labels from the content file the snippet names."""
    store = Store(tmp_path)
    ids = sample_pass(store)
    content = store.captures_dir / ids["configure"] / "raw/core.cmake/data/content/cmake-1.json"
    content.parent.mkdir(parents=True)
    content.write_text(
        json.dumps({"targets": {"a": {"type": "SHARED_LIBRARY", "labels": ["core"]}}})
    )
    _, out, _ = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert sorted(t.name for t in run.targets.nodes) == ["a", "b", "c"]
    labels = {t.name: t.labels for t in run.targets.nodes}
    assert labels == {"a": ("core",), "b": (), "c": ()}
    assert {t.name: t.artifacts[0].path for t in run.targets.nodes}["c"] == "c"
    assert [(a.kind, a.plugin, a.command) for a in run.attachments] == [
        ("cmake-content", "core.cmake", None)
    ]
    assert (tmp_path / run.attachments[0].path).is_file()


def test_no_configure_capture_gives_empty_targets_and_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A build alone is a usable run; the warning says why it has no targets."""
    sample_pass(Store(tmp_path), kinds=("build",))
    _, out, _ = _assemble(tmp_path, capsys)
    run = read_run(tmp_path / "runs" / out.strip())
    assert run.targets.nodes == ()
    assert run.warnings == ("no configure capture: the run has no targets",)


def test_repo_root_moves_the_root_source_paths_are_relative_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With --repo-root /work, the project at /work/project gets paths like project/..."""
    sample_pass(Store(tmp_path))
    _, out, _ = _assemble(tmp_path, capsys, "--repo-root", "/work")
    run = read_run(tmp_path / "runs" / out.strip())
    assert run.run.source_dir == "/work/project"
    assert run.run.source_root == "/work"
    configure = next(c for c in run.commands if c.session == "configure")
    assert (configure.working_dir.root, configure.working_dir.path) == ("source", "project")
    assert (
        schema_errors(json.loads((tmp_path / "runs" / out.strip() / "run.json").read_text())) == []
    )


def test_a_repo_root_that_is_not_an_ancestor_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The source directory must lie under --repo-root; nothing is written otherwise."""
    sample_pass(Store(tmp_path))
    code, out, err = _assemble(tmp_path, capsys, "--repo-root", "/elsewhere")
    assert code == 1
    assert out == ""
    assert "/elsewhere" in err
    assert not (tmp_path / "runs").exists()


_PROBE = """
class Probe:
    id = "acme.probe"
    version = "1.0"
    api_version = 1
    requires = ("core.cmake",)

    def assemble(self, ctx):
        records = ctx.records()
        first = records.commands[0]
        ctx.set_ext({"commands": len(records.commands), "captures": len(ctx.captures)})
        ctx.attach(ctx.captures[0].raw_dir / "probe.txt", kind="probe", command=first.id)
        return ()

PLUGIN = Probe()
"""

_THIEF = """
class Thief:
    id = "acme.thief"
    version = "1.0"
    api_version = 1
    requires = ("core.cmake",)

    def assemble(self, ctx):
        ctx.set_ext({"stolen": True})
        ctx.attach(ctx.captures[0].raw_dir.parent / "core.cmake" / "index.json", kind="x")
        return ()

PLUGIN = Thief()
"""


_BAD_EXT = """
class BadExt:
    id = "acme.badext"
    version = "1.0"
    api_version = 1
    requires = ("core.cmake",)

    def assemble(self, ctx):
        ctx.set_ext({"when": object()})
        return ()

PLUGIN = BadExt()
"""


def _give_probe_file(store: Store, capture_id: str) -> None:
    """What an ``acme.probe`` capture hook would have left in its raw directory."""
    raw = store.captures_dir / capture_id / "raw" / "acme.probe"
    raw.mkdir(parents=True)
    (raw / "probe.txt").write_text("probe")


def test_a_third_party_plugin_reads_the_records_and_writes_its_own_ext_and_attachment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """It requires core.cmake, sees its commands, and owns an ext key and an attachment."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=_PROBE)
    store = Store(tmp_path / "store")
    ids = sample_pass(store, kinds=("configure", "build"))
    _give_probe_file(store, ids["configure"])
    code = main(["assemble", "--store", str(store.root), "--plugins=core.*,acme.*"])
    run = read_run(store.runs_dir / capsys.readouterr().out.strip())
    assert code == 0
    assert run.ext == {"acme.probe": {"commands": len(run.commands), "captures": 2}}
    (attachment,) = [a for a in run.attachments if a.plugin == "acme.probe"]
    assert attachment.id == "acme.probe/0"
    assert attachment.command == run.commands[0].id
    assert (store.root / attachment.path).read_text() == "probe"
    assert [(p.id, p.status) for p in run.plugins] == [("core.cmake", "ok"), ("acme.probe", "ok")]


def test_a_plugin_attaching_a_file_of_another_plugin_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run is written, exit is 1, core.cmake is ok and the thief leaves nothing behind."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.thief", source=_THIEF)
    store = Store(tmp_path / "store")
    sample_pass(store, kinds=("configure", "build"))
    code = main(["assemble", "--store", str(store.root), "--plugins=core.*,acme.*"])
    captured = capsys.readouterr()
    run = read_run(store.runs_dir / captured.out.strip())
    assert code == 1
    assert {p.id: p.status for p in run.plugins} == {"core.cmake": "ok", "acme.thief": "failed"}
    assert run.ext == {}
    assert run.attachments == ()
    assert len(run.commands) == 2 * STEPS
    assert "acme.thief failed" in captured.err


def test_ext_data_that_is_not_json_fails_its_plugin_and_not_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The write of run.json would have crashed; now the plugin is recorded as failed."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.badext", source=_BAD_EXT)
    store = Store(tmp_path / "store")
    sample_pass(store, kinds=("configure", "build"))
    code = main(["assemble", "--store", str(store.root), "--plugins=core.*,acme.*"])
    captured = capsys.readouterr()
    run = read_run(store.runs_dir / captured.out.strip())
    assert code == 1
    assert {p.id: p.status for p in run.plugins} == {"core.cmake": "ok", "acme.badext": "failed"}
    assert run.ext == {}
