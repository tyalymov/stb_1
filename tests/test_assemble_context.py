"""What an assemble plugin may write into a run, and what survives a failed plugin."""

from __future__ import annotations

from pathlib import Path

import pytest

from longpole.errors import PluginError
from longpole.model import Manifest, PluginStatus, Tree
from longpole.paths import PathRoots, RootedPath
from longpole.plugins.api import AssembleContext, CaptureInput
from longpole.run import Command, RunDraft, RunHeader, RunRecords
from longpole.store import Operation

KEY = "2026-12-01_00-00-00.0000_aaaaaa"
BUILD = "2026-12-01_00-00-01.000"


def _command(command_id: str) -> Command:
    return Command(
        id=command_id,
        session="build",
        role="compile",
        command_line=None,
        argv=None,
        working_dir=RootedPath(root="build", path="."),
        result=0,
        start_ms=0,
        duration_ms=1,
        outputs=(),
        target=None,
        source=None,
        language=None,
        config=None,
        test_name=None,
        metrics=None,
        host_load=None,
        extra={},
    )


def _contexts(store: Path, draft: RunDraft, *plugin_ids: str) -> list[AssembleContext]:
    operation = Operation(
        key=KEY,
        kind="build",
        name=BUILD,
        path=store / KEY / "build" / BUILD,
        key_dir=store / KEY,
    )
    manifest = Manifest(tool_version="test", hook="postCMakeBuild")
    return [
        AssembleContext(
            plugin_id=plugin_id,
            run_id="run1",
            store_root=store,
            tree=Tree(build_dir="/b", cmake_version=None, generator=None),
            captures=(CaptureInput(kind="build", operation=operation, manifest=manifest),),
            roots=PathRoots.of(build_dir="/b", source_root="/s"),
            _draft=draft,
        )
        for plugin_id in plugin_ids
    ]


def _file(store: Path, name: str = "x.json") -> Path:
    path = store / KEY / "build" / BUILD / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    return path


def _header() -> RunHeader:
    return RunHeader(
        id="run1", labels=(), tool_version="test", build_dir="/b", source_dir="/s", source_root="/s"
    )


def _ok(*ids: str) -> tuple[PluginStatus, ...]:
    return tuple(PluginStatus(id=i, version="1", status="ok", elapsed_ms=0) for i in ids)


def test_set_ext_writes_only_the_owners_key(tmp_path: Path) -> None:
    """Two plugins each end up with their own entry under ext."""
    draft = RunDraft()
    mine, other = _contexts(tmp_path, draft, "acme.a", "acme.b")
    mine.set_ext({"n": 1})
    other.set_ext({"n": 2})
    mine.set_ext({"n": 3})
    run = draft.finish(_header(), _ok("acme.a", "acme.b"), ())
    assert run.ext == {"acme.a": {"n": 3}, "acme.b": {"n": 2}}


def test_attach_gives_ids_and_store_relative_paths(tmp_path: Path) -> None:
    """Attachments are numbered per plugin and point into the store."""
    draft = RunDraft()
    (ctx,) = _contexts(tmp_path, draft, "acme.a")
    ctx.set_records(RunRecords(commands=(_command("build:0"),)))
    first = ctx.attach(_file(tmp_path), kind="trace", command="build:0")
    second = ctx.attach(_file(tmp_path, "y.json"), kind="trace")
    run = draft.finish(_header(), _ok("acme.a"), ())
    assert (first, second) == ("acme.a/0", "acme.a/1")
    assert run.attachments[0].path == f"{KEY}/build/{BUILD}/x.json"
    assert run.attachments[0].command == "build:0"
    assert run.attachments[1].command is None


def test_attach_takes_only_files_cmake_wrote_for_the_pass(tmp_path: Path) -> None:
    """An operation's files and its key's content file, not a manifest or anything else."""
    draft = RunDraft()
    (ctx,) = _contexts(tmp_path, draft, "acme.a")
    content = tmp_path / KEY / "content" / "cmake-1.json"
    content.parent.mkdir(parents=True)
    content.write_text("{}")
    assert ctx.attach(content, kind="content") == "acme.a/0"
    for refused in (_file(tmp_path, "manifest.json"), tmp_path / KEY / "tree.json"):
        refused.write_text("{}")
        with pytest.raises(ValueError, match="not a file CMake wrote"):
            ctx.attach(refused, kind="trace")
    with pytest.raises(ValueError, match="not a file CMake wrote"):
        ctx.attach(tmp_path / "elsewhere.json", kind="trace")


def test_attach_to_an_unknown_command_raises(tmp_path: Path) -> None:
    """A command id must exist in the records."""
    draft = RunDraft()
    (ctx,) = _contexts(tmp_path, draft, "acme.a")
    file = _file(tmp_path)
    with pytest.raises(ValueError, match="unknown command"):
        ctx.attach(file, kind="trace", command="build:0")
    ctx.set_records(RunRecords(commands=(_command("build:0"),)))
    with pytest.raises(ValueError, match="unknown command"):
        ctx.attach(file, kind="trace", command="build:9")


def test_a_second_set_records_names_both_plugins(tmp_path: Path) -> None:
    """Only one plugin may hand over the records."""
    draft = RunDraft()
    first, second = _contexts(tmp_path, draft, "core.cmake", "acme.b")
    first.set_records(RunRecords())
    with pytest.raises(PluginError, match=r"acme\.b.*core\.cmake"):
        second.set_records(RunRecords())
    assert second.records() is not None


def test_finish_drops_what_a_failed_plugin_wrote(tmp_path: Path) -> None:
    """A failed plugin leaves no ext, attachments or records; the others keep theirs."""
    draft = RunDraft()
    core, bad, good = _contexts(tmp_path, draft, "core.cmake", "acme.bad", "acme.good")
    core.set_records(RunRecords(commands=(_command("build:0"),)))
    bad.set_ext({"x": 1})
    bad.attach(_file(tmp_path), kind="k")
    good.set_ext({"y": 2})
    good.attach(_file(tmp_path), kind="k", command="build:0")
    statuses = (
        *_ok("core.cmake"),
        PluginStatus(id="acme.bad", version="1", status="failed", elapsed_ms=0, message="boom"),
        *_ok("acme.good"),
    )
    run = draft.finish(_header(), statuses, ("w",))
    assert run.ext == {"acme.good": {"y": 2}}
    assert [a.plugin for a in run.attachments] == ["acme.good"]
    assert len(run.commands) == 1
    assert run.warnings == ("w",)
    assert run.plugins == statuses


def test_finish_without_the_records_owner_gives_empty_records_and_drops_their_attachments(
    tmp_path: Path,
) -> None:
    """When the records plugin failed, attachments that name its commands go too."""
    draft = RunDraft()
    core, good = _contexts(tmp_path, draft, "core.cmake", "acme.good")
    core.set_records(RunRecords(commands=(_command("build:0"),)))
    good.attach(_file(tmp_path), kind="k", command="build:0")
    good.attach(_file(tmp_path, "z.json"), kind="k")
    statuses = (
        PluginStatus(id="core.cmake", version="1", status="failed", elapsed_ms=0),
        *_ok("acme.good"),
    )
    run = draft.finish(_header(), statuses, ())
    assert run.commands == ()
    assert [a.id for a in run.attachments] == ["acme.good/1"]


def test_set_ext_refuses_data_json_cannot_hold(tmp_path: Path) -> None:
    """The plugin that hands over such data fails at the call, and nothing reaches the draft."""
    draft = RunDraft()
    (ctx,) = _contexts(tmp_path, draft, "acme.a")
    with pytest.raises(ValueError, match="not JSON"):
        ctx.set_ext({"x": object()})
    run = draft.finish(_header(), _ok("acme.a"), ())
    assert run.ext == {}


def test_set_ext_keeps_a_copy(tmp_path: Path) -> None:
    """Changing the dict after the call does not change the run."""
    draft = RunDraft()
    (ctx,) = _contexts(tmp_path, draft, "acme.a")
    data: dict[str, object] = {"n": 1}
    ctx.set_ext(data)
    data["n"] = 2
    assert draft.finish(_header(), _ok("acme.a"), ()).ext == {"acme.a": {"n": 1}}
