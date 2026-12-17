"""``longpole enrich`` reads a run and writes ``enriched.json`` next to it."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.enriched import read_enriched
from longpole.model import PluginStatus
from longpole.store import Store
from tests.support.plugins import install_plugin
from tests.support.runs import command, run_of, target, validate_enriched

RUN_ID = "20261217T101500.123Z-a1b2c3"


def _run(tmp_path: Path, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["enrich", "--store", str(tmp_path), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _store_with(tmp_path: Path, plugins: list[PluginStatus] | None = None) -> Store:
    store = Store(tmp_path)
    store.write_run(
        run_of(
            command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
            command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
            targets=[target("a::@1", "a")],
            plugins=plugins,
        )
    )
    return store


def test_the_run_id_is_printed_and_the_file_matches_its_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stdout is the id; runs/<id>/enriched.json exists, validates and reads back."""
    _store_with(tmp_path)
    code, out, err = _run(tmp_path, capsys)
    directory = tmp_path / "runs" / RUN_ID
    assert (code, out.strip()) == (0, RUN_ID)
    assert "2 actions, 3 files, 1 waits, 0 warnings" in err
    validate_enriched(directory)
    enriched = read_enriched(directory)
    assert [s.id for s in enriched.plugins] == [
        "core.actions",
        "core.files",
        "core.custom",
        "core.link_inputs",
        "core.tests",
        "core.schedule",
    ]
    assert [s.id for s in enriched.assemble.plugins] == ["core.cmake"]
    assert len(enriched.commands) == 2
    assert {tmp.name for tmp in (tmp_path / "runs").iterdir()} == {RUN_ID}


def test_the_run_is_found_by_reference_and_the_result_replaces_an_earlier_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A prefix names the run; enriching again rewrites the file."""
    store = _store_with(tmp_path)
    for _ in range(2):
        code, out, _ = _run(tmp_path, capsys, RUN_ID[:12])
        assert (code, out.strip()) == (0, RUN_ID)
    assert store.read_enriched("latest").graph.nodes != ()


def test_a_run_whose_core_cmake_failed_is_enriched_with_the_plugin_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The file is still written, with an empty graph; the exit code says something failed."""
    failed = PluginStatus(id="core.cmake", version="0", status="failed", elapsed_ms=1, message="x")
    _store_with(tmp_path, plugins=[failed])
    code, out, err = _run(tmp_path, capsys)
    assert (code, out.strip()) == (1, RUN_ID)
    assert "core.actions skipped: needs core.cmake, which failed in an earlier stage" in err
    enriched = read_enriched(tmp_path / "runs" / RUN_ID)
    assert enriched.graph.nodes == ()
    assert [s.status for s in enriched.plugins] == ["skipped"] * 6
    assert [s.status for s in enriched.assemble.plugins] == ["failed"]


def test_an_empty_run_gives_an_empty_graph(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing to group is not a failure."""
    Store(tmp_path).write_run(run_of())
    code, out, _ = _run(tmp_path, capsys)
    assert (code, out.strip()) == (0, RUN_ID)
    document = json.loads((tmp_path / "runs" / RUN_ID / "enriched.json").read_text())
    assert document["graph"] == {"nodes": [], "edges": []}
    validate_enriched(tmp_path / "runs" / RUN_ID)


def test_nothing_is_written_when_the_run_or_the_plugins_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Refusals come before any file."""
    _store_with(tmp_path)
    code, _, err = _run(tmp_path, capsys, "nope")
    assert (code, "nope" in err) == (1, True)
    assert _run(tmp_path, capsys, "--plugins=-core.*")[0] == 1
    assert not (tmp_path / "runs" / RUN_ID / "enriched.json").exists()
    assert main(["enrich", "--store", str(tmp_path / "empty")]) == 1


_PROBE = """
from longpole.enriched import PluginNode

class Probe:
    id = "acme.probe"
    version = "1.0"
    api_version = 1
    requires = ("core.actions",)

    def enrich(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_ext(action.id, {"seen": True})
        ctx.add_node(PluginNode(id="acme.probe.thing:1", type="acme.probe.thing", attrs={"n": 1}))
        return ()

PLUGIN = Probe()
"""

_BAD_TYPE = """
from longpole.enriched import PluginNode

class Bad:
    id = "acme.bad"
    version = "1.0"
    api_version = 1
    requires = ("core.actions",)

    def enrich(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_ext(action.id, {"seen": True})
        ctx.add_node(PluginNode(id="thing:1", type="thing", attrs={}))
        return ()

PLUGIN = Bad()
"""


def test_third_party_plugins_add_to_the_graph_and_a_refused_one_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A plugin writes its own ext and node type; an unprefixed type fails only that plugin."""
    site = tmp_path / "site"
    install_plugin(site, monkeypatch, plugin_id="acme.probe", source=_PROBE)
    install_plugin(site, monkeypatch, plugin_id="acme.bad", source=_BAD_TYPE)
    store = tmp_path / "store"
    _store_with(store)
    code, out, err = _run(store, capsys, "--plugins=core.*,acme.*")
    assert (code, out.strip()) == (1, RUN_ID)
    assert "acme.bad failed" in err
    enriched = read_enriched(store / "runs" / RUN_ID)
    assert {s.id: s.status for s in enriched.plugins if s.id.startswith("acme.")} == {
        "acme.bad": "failed",
        "acme.probe": "ok",
    }
    nodes = {e.node.id: e for e in enriched.graph.nodes}
    assert nodes["compile:a::@1:source:a.c"].ext == {"acme.probe": {"seen": True}}
    assert nodes["acme.probe.thing:1"].by == "acme.probe"
    assert "thing:1" not in nodes
    validate_enriched(store / "runs" / RUN_ID)


def test_a_run_directory_outside_the_store_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A copy of a run directory elsewhere would be enriched into the store's run of that name."""
    store = tmp_path / "store"
    _store_with(store)
    elsewhere = tmp_path / "elsewhere" / RUN_ID
    elsewhere.parent.mkdir()
    shutil.copytree(store / "runs" / RUN_ID, elsewhere)
    code, out, err = _run(store, capsys, str(elsewhere))
    assert (code, out) == (1, "")
    assert f"a run must be in the store {store}" in err
    assert not (store / "runs" / RUN_ID / "enriched.json").exists()


def test_a_run_directory_inside_the_store_is_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The path form still works for the store's own directory."""
    _store_with(tmp_path)
    code, out, _ = _run(tmp_path, capsys, str(tmp_path / "runs" / RUN_ID))
    assert (code, out.strip()) == (0, RUN_ID)


def test_a_failed_write_keeps_the_earlier_enriched_file_and_leaves_no_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The new file is built in a private directory and moved over the old one only when whole."""
    store = _store_with(tmp_path)
    assert _run(tmp_path, capsys)[0] == 0
    final = tmp_path / "runs" / RUN_ID / "enriched.json"
    before = final.read_bytes()
    enriched = read_enriched(final.parent)

    def broken(directory: Path, _enriched: object) -> None:
        (directory / "enriched.json").write_text("{half")
        raise OSError("disk full")

    monkeypatch.setattr("longpole.store.enrichedfile.write_enriched", broken)
    with pytest.raises(OSError, match="disk full"):
        store.write_enriched(RUN_ID, enriched)
    assert final.read_bytes() == before
    assert {path.name for path in (tmp_path / "runs").iterdir()} == {RUN_ID}
