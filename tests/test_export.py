"""``longpole export`` reads the stored report and renders it through the export plugins."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.store import Store
from tests.support.captures import START_MS, sample_pass
from tests.support.plugins import install_plugin
from tests.support.text import normalize

EXPORT_ONLY = """
class Draw:
    id = 'acme.draw'
    version = '1.0'
    api_version = 1

    def export(self, ctx):
        if ctx.format == "terminal":
            ctx.render("acme.probe", "probe says " + str(ctx.section("acme.probe").data["widgets"]))
        return ()


PLUGIN = Draw()
"""


def _recorded_store(tmp_path: Path) -> Store:
    """A store holding the sample pass, not analyzed yet."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build")
    return store


def _without_timeline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Store:
    """A store holding the sample pass, analyzed, its report stripped of ``core.timeline``."""
    store = _recorded_store(tmp_path)
    assert main(["analyze", "--store", str(store.root)]) == 0
    capsys.readouterr()
    path = store.report_path(store.find_build())
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["sections"]["core.timeline"]
    path.write_text(json.dumps(document), encoding="utf-8")
    return store


def _analyzed_store(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    """A store holding the sample pass, analyzed."""
    store = _recorded_store(tmp_path)
    assert main(["analyze", "--store", str(store.root)]) == 0
    capsys.readouterr()
    return store.root


def _build_name(store: Path) -> str:
    """The folder name of the newest build of a store."""
    build = Store(store).find_build()
    assert build is not None and build.name is not None
    return build.name


def test_no_format_prints_the_terminal_tables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report is viewed again without analyzing it."""
    store = _analyzed_store(tmp_path, capsys)
    assert main(["export", "--store", str(store)]) == 0
    out = normalize(capsys.readouterr().out)
    assert "slowest targets" in out and "critical path" in out


def test_formats_go_to_files_or_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A path writes a file, '-' prints; both formats can be asked for at once."""
    store = _analyzed_store(tmp_path, capsys)
    name = _build_name(store)
    trace, snapshot = tmp_path / "trace.json", tmp_path / "run.md"
    argv = ["export", name[:16], "--store", str(store)]
    assert main([*argv, "--perfetto", str(trace), "--markdown", str(snapshot)]) == 0
    assert json.loads(trace.read_text("utf-8"))["otherData"]["build"] == name
    assert normalize(snapshot.read_text("utf-8")).startswith(f"## longpole: build `{name}`")
    assert not capsys.readouterr().out.strip()

    assert main([*argv, "--perfetto", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["displayTimeUnit"] == "ms"
    assert main([*argv, "--markdown", "-"]) == 0
    assert "```mermaid" in capsys.readouterr().out


def test_the_exporters_need_no_plugins_and_a_core_mask_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The built-in exporters are always on; a mask naming the core says it does nothing."""
    store = _analyzed_store(tmp_path, capsys)
    trace = tmp_path / "trace.json"
    assert main(["export", "--store", str(store), "--perfetto", str(trace)]) == 0
    assert json.loads(trace.read_text("utf-8"))["traceEvents"]
    for masks in ("core.*,clang", "-core.perfetto"):
        assert main(["export", "--store", str(store), f"--plugins={masks}"]) == 1
        assert "matches only built-in ids" in normalize(capsys.readouterr().err)


def test_a_missing_timeline_fails_perfetto_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report without core.timeline gives no trace, a message, and exit 1."""
    store = _without_timeline(tmp_path, capsys)
    trace = tmp_path / "trace.json"
    argv = [
        "export",
        "--store",
        str(store.root),
        "--perfetto",
        str(trace),
    ]
    assert main(argv) == 1
    err = normalize(capsys.readouterr().err)
    assert "core.perfetto failed" in err and "no core.timeline section" in err
    assert "perfetto document; nothing written" in err
    assert not trace.exists()


def test_a_build_without_a_report_says_to_analyze_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The error names the build and the command to run; an empty store names plain analyze."""
    store = _recorded_store(tmp_path)
    build = store.find_build()
    assert build is not None
    assert main(["export", "--store", str(store.root)]) == 1
    err = normalize(capsys.readouterr().err)
    assert f"no report for build {build.id}" in err
    assert f"`longpole analyze --build {build.name}`" in err
    empty = tmp_path / "empty"
    assert main(["export", "--store", str(empty)]) == 1
    err = normalize(capsys.readouterr().err)
    assert f"no report in {empty}" in err and "run `longpole analyze` first" in err


def test_a_reference_names_the_build_whose_report_to_draw(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """latest~1 draws the report of the build before the newest, by its own header."""
    store = _recorded_store(tmp_path)
    sample_pass(store, tmp_path / "build", kinds=("build",), start_ms=START_MS + 60_000)
    older = store.find_build("latest~1")
    assert older is not None
    assert main(["analyze", "--store", str(store.root), "--build", "latest~1"]) == 0
    capsys.readouterr()
    assert main(["export", "latest~1", "--store", str(store.root)]) == 0
    assert f"build {older.name}" in normalize(capsys.readouterr().out)
    assert main(["export", "--store", str(store.root)]) == 1
    assert "no report for build" in normalize(capsys.readouterr().err)


def test_a_section_nobody_draws_is_shown_as_a_tree_and_a_plugin_can_draw_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A section no exporter knows gets the generic tree; an exporter replaces it.

    Plugins write no sections, so the report is given one by hand.
    """
    store = _recorded_store(tmp_path)
    assert main(["analyze", "--store", str(store.root)]) == 0
    capsys.readouterr()
    path = store.report_path(store.find_build())
    document = json.loads(path.read_text(encoding="utf-8"))
    document["sections"]["acme.probe"] = {"version": 1, "data": {"names": ["a", "b"], "widgets": 7}}
    path.write_text(json.dumps(document), encoding="utf-8")
    assert main(["export", "--store", str(store.root)]) == 0
    assert "acme.probe names: a, b widgets: 7" in normalize(capsys.readouterr().out)

    install_plugin(
        tmp_path / "pkg2", monkeypatch, plugin_id="acme.draw", source=EXPORT_ONLY, dist="d2"
    )
    assert main(["export", "--store", str(store.root), "--plugins=acme.draw"]) == 0
    out = normalize(capsys.readouterr().out)
    assert "probe says 7" in out and "widgets" not in out


def test_a_report_without_a_timeline_exports_text_formats_with_exit_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """core.perfetto needs the timeline, but only a perfetto export may fail for it."""
    store = _without_timeline(tmp_path, capsys)
    snapshot = tmp_path / "run.md"
    assert main(["export", "--store", str(store.root)]) == 0
    assert main(["export", "--store", str(store.root), "--markdown", str(snapshot)]) == 0
    assert snapshot.is_file()
    capsys.readouterr()
    assert main(["export", "--store", str(store.root), "--perfetto", "-"]) == 1
    captured = capsys.readouterr()
    assert "core.perfetto failed" in normalize(captured.err)


def test_standard_output_takes_one_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two documents on one stream cannot be told apart."""
    store = _analyzed_store(tmp_path, capsys)
    argv = ["export", "--store", str(store), "--markdown", "-", "--perfetto", "-"]
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert not captured.out.strip()
    assert "only one format can go to standard output" in normalize(captured.err)
