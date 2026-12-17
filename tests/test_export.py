"""``longpole export`` reads the stored report and renders it through the export plugins."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.store import Store
from tests.support.cmake import CMakeProject
from tests.support.plugins import install_plugin
from tests.support.reports import sample_run

RUN_ID = "20261217T101500.123Z-a1b2c3"

ANALYZE_ONLY = """
class Probe:
    id = 'acme.probe'
    version = '1.0'
    api_version = 1
    requires = ()

    def analyze(self, ctx):
        ctx.set_section({"widgets": 7, "names": ["a", "b"]}, version=1)
        return ()


PLUGIN = Probe()
"""

EXPORT_ONLY = """
class Draw:
    id = 'acme.draw'
    version = '1.0'
    api_version = 1
    requires = ('acme.probe',)

    def export(self, ctx):
        if ctx.format == "terminal":
            ctx.render("acme.probe", "probe says " + str(ctx.section("acme.probe").data["widgets"]))
        return ()


PLUGIN = Draw()
"""


def _analyzed_store(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    """A store holding the sample run, enriched and analyzed."""
    store = Store(tmp_path / "store")
    store.write_run(sample_run())
    for command in ("enrich", "analyze"):
        assert main([command, "--store", str(store.root)]) == 0
    capsys.readouterr()
    return store.root


def test_no_format_prints_the_terminal_tables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report is viewed again without analyzing it."""
    store = _analyzed_store(tmp_path, capsys)
    assert main(["export", "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert "slowest targets" in out and "critical path" in out


def test_formats_go_to_files_or_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A path writes a file, '-' prints; both formats can be asked for at once."""
    store = _analyzed_store(tmp_path, capsys)
    trace, snapshot = tmp_path / "trace.json", tmp_path / "run.md"
    argv = ["export", RUN_ID[:12], "--store", str(store)]
    assert main([*argv, "--perfetto", str(trace), "--markdown", str(snapshot)]) == 0
    assert json.loads(trace.read_text("utf-8"))["otherData"]["run_id"] == RUN_ID
    assert snapshot.read_text("utf-8").startswith(f"## longpole: run `{RUN_ID}`")
    assert capsys.readouterr().out == ""

    assert main([*argv, "--perfetto", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["displayTimeUnit"] == "ms"
    assert main([*argv, "--markdown", "-"]) == 0
    assert "```mermaid" in capsys.readouterr().out


def test_a_single_exporter_is_enough_without_listing_the_analyzers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The analyzers it requires are not selected; the report says how they ended."""
    store = _analyzed_store(tmp_path, capsys)
    trace = tmp_path / "trace.json"
    assert main(["export", "--store", str(store), "--plugins=core.perfetto"]) == 0
    capsys.readouterr()
    assert (
        main(["export", "--store", str(store), "--plugins=core.perfetto", "--perfetto", str(trace)])
        == 0
    )
    assert json.loads(trace.read_text("utf-8"))["traceEvents"]


def test_a_missing_timeline_skips_perfetto_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Analyzing without core.timeline leaves no trace, a message, and exit 1."""
    store = Store(tmp_path / "store")
    store.write_run(sample_run())
    assert main(["enrich", "--store", str(store.root)]) == 0
    assert (
        main(
            [
                "analyze",
                "--store",
                str(store.root),
                "--plugins=core.*,-core.timeline,-core.perfetto",
            ]
        )
        == 0
    )
    capsys.readouterr()
    trace = tmp_path / "trace.json"
    argv = [
        "export",
        "--store",
        str(store.root),
        "--plugins=core.perfetto",
        "--perfetto",
        str(trace),
    ]
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "core.perfetto skipped" in err and "perfetto document; nothing written" in err
    assert not trace.exists()


def test_a_run_without_a_report_says_to_analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The error names the command to run."""
    store = Store(tmp_path / "store")
    store.write_run(sample_run())
    assert main(["export", "--store", str(store.root)]) == 1
    assert f"longpole analyze {RUN_ID}" in capsys.readouterr().err


def test_a_section_nobody_draws_is_shown_as_a_tree_and_a_plugin_can_draw_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An analyze-only plugin's section gets the generic tree; an exporter replaces it."""
    store = Store(tmp_path / "store")
    store.write_run(sample_run())
    install_plugin(tmp_path / "pkg", monkeypatch, plugin_id="acme.probe", source=ANALYZE_ONLY)
    assert main(["enrich", "--store", str(store.root), "--plugins=core.*,acme.probe"]) == 0
    assert main(["analyze", "--store", str(store.root), "--plugins=core.*,acme.probe"]) == 0
    capsys.readouterr()
    assert main(["export", "--store", str(store.root), "--plugins=core.*,acme.probe"]) == 0
    out = capsys.readouterr().out
    assert "acme.probe\n  names: a, b\n  widgets: 7" in out

    install_plugin(
        tmp_path / "pkg2", monkeypatch, plugin_id="acme.draw", source=EXPORT_ONLY, dist="d2"
    )
    assert main(["export", "--store", str(store.root), "--plugins=acme.draw"]) == 0
    out = capsys.readouterr().out
    assert "probe says 7" in out and "widgets" not in out


def test_a_report_without_a_timeline_exports_text_formats_with_exit_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """core.perfetto needs the timeline, but only a perfetto export may fail for it."""
    store = Store(tmp_path / "store")
    store.write_run(sample_run())
    assert main(["enrich", "--store", str(store.root)]) == 0
    masks = "--plugins=core.*,-core.timeline,-core.perfetto"
    assert main(["analyze", "--store", str(store.root), masks]) == 0
    capsys.readouterr()
    snapshot = tmp_path / "run.md"
    assert main(["export", "--store", str(store.root)]) == 0
    assert main(["export", "--store", str(store.root), "--markdown", str(snapshot)]) == 0
    assert snapshot.is_file()
    capsys.readouterr()
    assert main(["export", "--store", str(store.root), "--perfetto", "-"]) == 1
    captured = capsys.readouterr()
    assert "core.perfetto skipped" in captured.err


def test_standard_output_takes_one_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two documents on one stream cannot be told apart."""
    store = _analyzed_store(tmp_path, capsys)
    argv = ["export", "--store", str(store), "--markdown", "-", "--perfetto", "-"]
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "only one format can go to standard output" in captured.err


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_gives_markdown_and_perfetto(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real build exports to both formats from the report alone."""
    store = tmp_path / "store"
    assert main(["enable", str(chain.build_dir), "--store", str(store)]) == 0
    chain.configure()
    chain.build()
    for command in ("assemble", "enrich", "analyze"):
        assert main([command, "--store", str(store)]) == 0
    capsys.readouterr()
    trace, snapshot = tmp_path / "trace.json", tmp_path / "run.md"
    argv = ["export", "--store", str(store), "--perfetto", str(trace), "--markdown", str(snapshot)]
    assert main(argv) == 0
    names = {e["name"] for e in json.loads(trace.read_text("utf-8"))["traceEvents"]}
    assert {"c link", "b link"} <= names
    assert "gantt" in snapshot.read_text("utf-8")
