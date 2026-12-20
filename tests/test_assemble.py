"""``longpole assemble`` turns a build and the operations that belong with it into a run."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.run import Run, read_run
from longpole.store import Store
from tests.support.captures import START_MS, StepSpec, sample_pass, sample_steps
from tests.support.plugins import install_plugin
from tests.support.schemas import schema_errors


def _steps(tmp_path: Path, *kinds: str) -> list[StepSpec]:
    """The sample snippets of the given kinds, for counting."""
    return [step for kind in kinds for step in sample_steps(kind, tmp_path / "build")]


def _assemble(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, str, str]:
    code = main(["assemble", "--store", str(tmp_path / "store"), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _run(tmp_path: Path, out: str) -> Run:
    """The run whose id ``assemble`` printed."""
    return read_run(tmp_path / "store" / "runs" / out.strip())


def _pass(
    tmp_path: Path,
    *,
    kinds: tuple[str, ...] = ("configure", "build", "test"),
    start_ms: int = START_MS,
    labels: tuple[str, ...] = (),
) -> dict[str, str]:
    """Record a sample pass of ``tmp_path/build`` into ``tmp_path/store``."""
    return sample_pass(
        Store(tmp_path / "store"), tmp_path / "build", kinds=kinds, start_ms=start_ms, labels=labels
    )


def test_the_run_id_is_printed_and_the_run_matches_its_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stdout is the id; runs/<id>/run.json exists and obeys the published schema."""
    ids = _pass(tmp_path)
    code, out, err = _assemble(tmp_path, capsys)
    run_id = out.strip()
    assert code == 0
    path = tmp_path / "store" / "runs" / run_id / "run.json"
    assert schema_errors(json.loads(path.read_text())) == []
    assert err.splitlines()[-1] == (
        f"longpole: run {run_id} from configure {ids['configure']}, build {ids['build']}, "
        f"test {ids['test']}; 0 warnings"
    )


def test_sessions_follow_the_pipeline_with_span_times_host_and_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One session per operation; time is the span of its commands; host and tree come along."""
    ids = _pass(tmp_path, kinds=("configure", "build", "test", "install"))
    _, out, _ = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    assert [s.kind for s in run.sessions] == ["configure", "build", "test", "install"]
    assert [s.capture for s in run.sessions] == [
        ids["configure"],
        ids["build"],
        ids["test"],
        ids["install"],
    ]
    build = run.sessions[1]
    starts = [c.start_ms for c in run.commands if c.session == "build"]
    ends = [c.start_ms + c.duration_ms for c in run.commands if c.session == "build"]
    assert build.start_ms == min(starts)
    assert build.start_ms + build.duration_ms == max(ends)
    assert build.hook == "postCMakeBuild"
    assert (build.data_version.major, build.data_version.minor) == (1, 2)
    assert build.environment.cmake_version == "4.5.0"
    assert build.environment.generator == "Ninja"
    assert build.host is not None
    assert build.host.os_name == "macOS"
    assert build.host.logical_cpus == 12


def test_one_command_per_snippet_numbered_by_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command count equals the snippet count, and ids follow the start times."""
    _pass(tmp_path)
    _, out, _ = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    assert len(run.commands) == len(_steps(tmp_path, "configure", "build", "test"))
    build = [c for c in run.commands if c.session == "build"]
    assert [c.id for c in build] == [f"build:{n}" for n in range(len(build))]
    assert [c.start_ms for c in build] == sorted(c.start_ms for c in build)
    assert build[0].role == "cmakeBuild"


def test_labels_are_the_union_of_the_operations_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Labels of the configure and the build end up on the run, first seen first."""
    _pass(tmp_path, kinds=("configure",), labels=("sha:abc", "ci"))
    _pass(tmp_path, kinds=("build",), labels=("ci", "nightly"))
    _, out, _ = _assemble(tmp_path, capsys)
    assert _run(tmp_path, out).run.labels == ("sha:abc", "ci", "nightly")


def test_the_newest_build_of_the_store_is_taken_whatever_its_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two trees in one store: the build that started last makes the run, with its own tree."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "a" / "build", kinds=("configure", "build"))
    newer = sample_pass(
        store, tmp_path / "b" / "build", kinds=("configure", "build"), start_ms=START_MS + 60_000
    )
    _, out, _ = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    assert [s.capture for s in run.sessions] == [newer["configure"], newer["build"]]
    assert run.run.build_dir == str((tmp_path / "b" / "build").resolve())


def test_build_picks_an_older_build_with_its_own_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--build names a build; the tests are those before the next build of the key."""
    ids = _pass(tmp_path)
    newer = _pass(tmp_path, kinds=("build", "test"), start_ms=START_MS + 60_000)
    older_name = ids["build"].rsplit("/", 1)[1]
    _, out, _ = _assemble(tmp_path, capsys, "--build", older_name)
    run = _run(tmp_path, out)
    assert [s.capture for s in run.sessions] == [ids["configure"], ids["build"], ids["test"]]
    _, out, _ = _assemble(tmp_path, capsys)
    assert [s.capture for s in _run(tmp_path, out).sessions] == [
        ids["configure"],
        newer["build"],
        newer["test"],
    ]


def test_build_that_names_no_build_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """A configure key is not a build; nothing is written."""
    ids = _pass(tmp_path, kinds=("configure",))
    with caplog.at_level(logging.ERROR):
        code, out, _ = _assemble(tmp_path, capsys, "--build", ids["configure"].split("/")[0])
    assert code == 1
    assert out == ""
    assert "no operation matches" in caplog.text
    assert not (tmp_path / "store" / "runs").exists()


def test_a_store_without_a_build_gives_an_empty_run_with_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 0, no sessions, no build dir, and the warning is in the file and on stderr."""
    store = tmp_path / "store"
    code, out, err = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    assert code == 0
    assert run.sessions == ()
    assert run.run.build_dir is None
    assert run.warnings == (f"no build recorded in {store}",)
    assert f"no build recorded in {store}" in err
    assert f"from no build in {store};" in err


def test_plugins_record_core_cmake_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The plugin list holds what ran and how it ended."""
    _pass(tmp_path)
    _, out, _ = _assemble(tmp_path, capsys)
    (status,) = _run(tmp_path, out).plugins
    assert (status.id, status.status) == ("core.cmake", "ok")


def test_a_build_without_its_configure_has_no_targets_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A build alone is a usable run; the warning is in run.json and on the log."""
    ids = _pass(tmp_path, kinds=("build",))
    _, out, err = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    key = ids["build"].split("/")[0]
    warning = f"configure of {key} not recorded: reconfigure once; the run has no targets"
    assert run.targets.nodes == ()
    assert run.warnings == (warning,)
    assert warning in err


def test_source_dir_comes_from_the_configure_reply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The header keeps the source tree CMake reported; paths under it are rooted."""
    _pass(tmp_path)
    _, out, _ = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    source = str(tmp_path.resolve())
    assert run.run.build_dir == f"{source}/build"
    assert run.run.source_dir == source
    assert run.run.source_root == source
    assert run.run.source_spellings == (source,)
    assert f"{source}/build" in run.run.build_spellings
    compile_command = next(c for c in run.commands if c.role == "compile")
    assert compile_command.source is not None
    assert compile_command.source.root == "build"


def test_a_corrupt_snippet_fails_the_command_and_names_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The operation stays on disk for a fix; the error says which snippet is broken."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    victim = sorted((tmp_path / "store" / ids["build"]).glob("*.json"))[1]
    victim.write_text("{broken", encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        code, _, _ = _assemble(tmp_path, capsys)
    assert code == 1
    assert victim.name in caplog.text


def test_an_unreadable_reply_leaves_the_source_dir_unknown_and_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broken File API reply does not stop the run; the plugin that reads it fails alone."""
    ids = _pass(tmp_path, kinds=("configure", "build"))
    reply = tmp_path / "store" / ids["configure"] / "fileapi"
    for target in reply.glob("codemodel-*.json"):
        target.write_text("{not json", encoding="utf-8")
    code, out, _ = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    assert code == 1
    assert run.run.source_dir is None
    assert any(w.startswith("source directory unknown") for w in run.warnings)


def test_the_run_carries_the_target_graph_of_the_configure_reply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nodes and edges come from the reply; labels from the content file the snippets name."""
    ids = _pass(tmp_path)
    key_dir = tmp_path / "store" / ids["configure"].split("/")[0]
    (content,) = (key_dir / "content").iterdir()
    content.write_text(
        json.dumps({"targets": {"a": {"type": "SHARED_LIBRARY", "labels": ["core"]}}})
    )
    _, out, _ = _assemble(tmp_path, capsys)
    run = _run(tmp_path, out)
    assert sorted(t.name for t in run.targets.nodes) == ["a", "b", "c"]
    labels = {t.name: t.labels for t in run.targets.nodes}
    assert labels == {"a": ("core",), "b": (), "c": ()}
    assert {t.name: t.artifacts[0].path for t in run.targets.nodes}["c"] == "c"
    assert [(a.kind, a.plugin, a.command) for a in run.attachments] == [
        ("cmake-content", "core.cmake", None)
    ]
    assert (tmp_path / "store" / run.attachments[0].path) == content


def test_repo_root_moves_the_root_source_paths_are_relative_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With --repo-root one level up, the project's paths gain its directory name."""
    _pass(tmp_path)
    above = tmp_path.resolve().parent
    _, out, _ = _assemble(tmp_path, capsys, "--repo-root", str(above))
    run = _run(tmp_path, out)
    assert run.run.source_dir == str(tmp_path.resolve())
    assert run.run.source_root == str(above)
    configure = next(c for c in run.commands if c.session == "configure")
    assert (configure.working_dir.root, configure.working_dir.path) == ("source", tmp_path.name)
    path = tmp_path / "store" / "runs" / out.strip() / "run.json"
    assert schema_errors(json.loads(path.read_text())) == []


def test_a_repo_root_that_is_not_an_ancestor_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The source directory must lie under --repo-root; nothing is written otherwise."""
    _pass(tmp_path)
    code, out, err = _assemble(tmp_path, capsys, "--repo-root", "/elsewhere")
    assert code == 1
    assert out == ""
    assert "/elsewhere" in err
    assert not (tmp_path / "store" / "runs").exists()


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
        snippet = ctx.captures[0].operation.snippet_paths()[0]
        ctx.attach(snippet, kind="probe", command=first.id)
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
        ctx.attach(ctx.captures[0].operation.path / "manifest.json", kind="x")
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


def test_a_third_party_plugin_reads_the_records_and_writes_its_own_ext_and_attachment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """It requires core.cmake, sees its commands, and owns an ext key and an attachment."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=_PROBE)
    store = Store(tmp_path / "store")
    ids = sample_pass(store, tmp_path / "build", kinds=("configure", "build"))
    code = main(["assemble", "--store", str(store.root), "--plugins=core.*,acme.*"])
    run = read_run(store.runs_dir / capsys.readouterr().out.strip())
    assert code == 0
    assert run.ext == {"acme.probe": {"commands": len(run.commands), "captures": 2}}
    (attachment,) = [a for a in run.attachments if a.plugin == "acme.probe"]
    assert attachment.id == "acme.probe/0"
    assert attachment.command == run.commands[0].id
    assert attachment.path == f"{ids['configure']}/configure-000.json"
    assert [(p.id, p.status) for p in run.plugins] == [("core.cmake", "ok"), ("acme.probe", "ok")]


def test_a_plugin_attaching_a_manifest_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run is written, exit is 1, core.cmake is ok and the thief leaves nothing behind."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.thief", source=_THIEF)
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure", "build"))
    code = main(["assemble", "--store", str(store.root), "--plugins=core.*,acme.*"])
    captured = capsys.readouterr()
    run = read_run(store.runs_dir / captured.out.strip())
    assert code == 1
    assert {p.id: p.status for p in run.plugins} == {"core.cmake": "ok", "acme.thief": "failed"}
    assert run.ext == {}
    assert [a.plugin for a in run.attachments] == ["core.cmake"]
    assert len(run.commands) == len(_steps(tmp_path, "configure", "build"))
    assert "acme.thief failed" in captured.err


def test_ext_data_that_is_not_json_fails_its_plugin_and_not_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The write of run.json would have crashed; now the plugin is recorded as failed."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.badext", source=_BAD_EXT)
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure", "build"))
    code = main(["assemble", "--store", str(store.root), "--plugins=core.*,acme.*"])
    captured = capsys.readouterr()
    run = read_run(store.runs_dir / captured.out.strip())
    assert code == 1
    assert {p.id: p.status for p in run.plugins} == {"core.cmake": "ok", "acme.badext": "failed"}
    assert run.ext == {}
