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
            tree=Tree(build_dir="/b", cmake_version=None, generator=None),
            captures=(CaptureInput(kind="build", operation=operation, manifest=manifest),),
            roots=PathRoots.of(build_dir="/b", source_root="/s"),
            _draft=draft,
        )
        for plugin_id in plugin_ids
    ]


def _header() -> RunHeader:
    return RunHeader(
        labels=(), tool_version="test", build_dir="/b", source_dir="/s", source_root="/s"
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


def test_a_second_set_records_names_both_plugins(tmp_path: Path) -> None:
    """Only one plugin may hand over the records."""
    draft = RunDraft()
    first, second = _contexts(tmp_path, draft, "core.cmake", "acme.b")
    first.set_records(RunRecords())
    with pytest.raises(PluginError, match=r"acme\.b.*core\.cmake"):
        second.set_records(RunRecords())
    assert second.records() is not None


def test_finish_drops_what_a_failed_plugin_wrote(tmp_path: Path) -> None:
    """A failed plugin leaves no ext or records; the others keep theirs."""
    draft = RunDraft()
    core, bad, good = _contexts(tmp_path, draft, "core.cmake", "acme.bad", "acme.good")
    core.set_records(RunRecords(commands=(_command("build:0"),)))
    bad.set_ext({"x": 1})
    good.set_ext({"y": 2})
    statuses = (
        *_ok("core.cmake"),
        PluginStatus(id="acme.bad", version="1", status="failed", elapsed_ms=0, message="boom"),
        *_ok("acme.good"),
    )
    run = draft.finish(_header(), statuses, ("w",))
    assert run.ext == {"acme.good": {"y": 2}}
    assert len(run.commands) == 1
    assert run.warnings == ("w",)
    assert run.plugins == statuses


def test_finish_without_the_records_owner_gives_empty_records(tmp_path: Path) -> None:
    """Records a plugin set before it failed do not reach the run."""
    draft = RunDraft()
    (core,) = _contexts(tmp_path, draft, "core.cmake")
    core.set_records(RunRecords(commands=(_command("build:0"),)))
    statuses = (PluginStatus(id="core.cmake", version="1", status="failed", elapsed_ms=0),)
    run = draft.finish(_header(), statuses, ())
    assert run.commands == ()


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
