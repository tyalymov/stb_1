"""``longpole analyze`` reads a build from the store, writes its report and prints it."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from longpole.cli import main
from longpole.plugins import core_schedule, core_summary, core_timeline
from longpole.report import REPORT_FILE, read_report
from longpole.store import Store
from tests.support.captures import START_MS, sample_pass
from tests.support.cmake import CMakeProject
from tests.support.plugins import install_plugin
from tests.support.reports import validate_report

SECTIONS = {
    "core.summary",
    "core.critical_path",
    "core.utilization",
    "core.sizes",
    "core.tests",
    "core.timeline",
}


def _store(tmp_path: Path, kinds: tuple[str, ...] = ("configure", "build", "test")) -> Store:
    """A store with the sample pass of a tree at ``tmp_path/src/build``."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "src" / "build", kinds=kinds)
    return store


def _two_builds(tmp_path: Path) -> tuple[Store, dict[str, str], dict[str, str]]:
    """The sample pass, then a second build and test run a minute later in the same key."""
    store = Store(tmp_path / "store")
    older = sample_pass(store, tmp_path / "src" / "build")
    newer = sample_pass(
        store, tmp_path / "src" / "build", kinds=("build", "test"), start_ms=START_MS + 60_000
    )
    return store, older, newer


def _report_path(store: Store) -> Path:
    """Where the report of the newest build lies."""
    return store.report_path(store.find_build())


def _summary(path: Path) -> Any:
    """The data of the ``core.summary`` section of a written report, as parsed JSON."""
    return json.loads(path.read_text("utf-8"))["sections"]["core.summary"]["data"]


def _analyze(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["analyze", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_report_is_written_under_the_key_valid_and_printed_as_tables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """report.json lies in the build's key, validates and reads back; stderr has one line."""
    store = _store(tmp_path)
    build = store.find_build()
    assert build is not None
    code, out, err = _analyze(capsys, "--store", str(store.root))
    path = build.key_dir / "reports" / str(build.name) / REPORT_FILE
    assert code == 0
    validate_report(path)
    report = read_report(path)
    assert set(report.sections) == SECTIONS
    assert [s.status for s in report.plugins] == ["ok"] * len(report.plugins)
    assert (report.header.build, report.header.key) == (build.name, build.key)
    assert report.header.build_dir == os.path.realpath(tmp_path / "src" / "build")
    assert "slowest targets" in out and "critical path" in out
    assert f"build {build.name}" in out
    assert f"longpole: wrote {path}: 6 sections, 0 plugins not ok" in err


def test_every_plugin_gets_one_status_over_its_stages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """core.tests enriches and analyzes, and is listed once; exporters are not listed."""
    store = _store(tmp_path)
    assert _analyze(capsys, "--store", str(store.root))[0] == 0
    ids = [status.id for status in read_report(_report_path(store)).plugins]
    assert len(ids) == len(set(ids))
    assert {"core.actions", "core.tests", "core.summary"} <= set(ids)
    assert not {"core.terminal", "core.markdown", "core.perfetto"} & set(ids)


def test_json_output_is_the_report_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--output-format json prints exactly what report.json holds, and nothing else."""
    store = _store(tmp_path)
    code, out, _ = _analyze(capsys, "--store", str(store.root), "--output-format", "json")
    assert code == 0
    assert json.loads(out) == json.loads(_report_path(store).read_text("utf-8"))


def test_top_limits_the_tables(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--top 1 keeps one row in the slowest-items tables of the report."""
    store = _store(tmp_path)
    args = ("--store", str(store.root), "--top", "1", "--output-format", "json")
    code, out, _ = _analyze(capsys, *args)
    assert code == 0
    summary = json.loads(out)["sections"]["core.summary"]["data"]
    assert len(summary["slowest_targets"]) == 1


@pytest.mark.parametrize("top", ["0", "-1"])
def test_top_below_one_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], top: str
) -> None:
    """--top 0 would empty every table and --top -1 would drop the last row."""
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root), "--top", top)
    assert (code, out) == (1, "")
    assert "--top must be at least 1" in err
    assert not _report_path(store).exists()


def test_build_picks_the_older_build_with_its_own_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """latest~1 and a prefix name the older build; each report has the test run of its build."""
    store, older, newer = _two_builds(tmp_path)
    older_name = older["build"].rsplit("/", 1)[1]
    for ref in ("latest~1", older_name[:-2]):
        args = ("--store", str(store.root), "--build", ref, "--output-format", "json")
        code, out, _ = _analyze(capsys, *args)
        document = json.loads(out)
        sessions = document["sections"]["core.summary"]["data"]["sessions"]
        assert (code, document["header"]["build"]) == (0, older_name)
        assert [s["operation"] for s in sessions if s["kind"] == "test"] == [older["test"]]
    code, out, _ = _analyze(capsys, "--store", str(store.root), "--output-format", "json")
    sessions = json.loads(out)["sections"]["core.summary"]["data"]["sessions"]
    assert code == 0
    assert [s["operation"] for s in sessions if s["kind"] == "test"] == [newer["test"]]
    key_dir = store.root / older["build"].split("/")[0]
    reports = sorted(path.name for path in (key_dir / "reports").iterdir())
    assert reports == sorted(op.rsplit("/", 1)[1] for op in (older["build"], newer["build"]))


def test_repo_root_moves_the_source_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Source paths are relative to --repo-root, which must contain the source directory."""
    store = _store(tmp_path)
    args = ("--store", str(store.root), "--output-format", "json")
    code, out, _ = _analyze(capsys, *args, "--repo-root", str(tmp_path))
    header = json.loads(out)["header"]
    assert code == 0
    assert header["source_dir"] == os.path.realpath(tmp_path / "src")
    assert header["source_root"] == os.path.realpath(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    code, out, err = _analyze(capsys, *args, "--repo-root", str(tmp_path / "elsewhere"))
    assert (code, out) == (1, "")
    assert "does not contain the source directory" in err


def test_an_enrich_failure_skips_the_readers_of_its_data_and_the_report_still_stands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed core.schedule leaves no waits, so no critical path and no timeline."""

    def boom(ctx: object) -> tuple[str, ...]:
        raise RuntimeError("no schedule")

    monkeypatch.setattr(core_schedule.PLUGIN, "enrich", boom)
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root))
    assert code == 1
    assert "core.schedule failed: RuntimeError: no schedule" in err
    for reader in ("core.critical_path", "core.timeline"):
        assert f'{reader} skipped: needs "waited_for" from core.schedule, which failed' in err
    assert "slowest targets" in out
    report = read_report(_report_path(store))
    assert set(report.sections) == SECTIONS - {"core.critical_path", "core.timeline"}
    validate_report(_report_path(store))


def test_a_failed_timeline_is_the_only_not_ok_plugin_of_the_terminal_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The perfetto plugin does not draw the terminal, so it cannot add a skip of its own."""

    def boom(ctx: object) -> tuple[str, ...]:
        raise RuntimeError("no timeline")

    monkeypatch.setattr(core_timeline.PLUGIN, "analyze", boom)
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root))
    assert code == 1
    assert "slowest targets" in out
    assert "core.timeline failed" in err and "core.perfetto" not in err
    assert "1 plugin not ok" in err


def test_the_records_need_no_plugin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Reading CMake's files is core code, so one plugin that reads no graph runs alone."""
    store = _store(tmp_path)
    code, _, err = _analyze(capsys, "--store", str(store.root), "--plugins=core.utilization")
    assert code == 0, err
    report = read_report(_report_path(store))
    assert [status.id for status in report.plugins] == ["core.utilization"]
    assert list(report.sections) == ["core.utilization"]


def test_a_selection_without_the_writer_of_a_type_is_refused_before_anything_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without core.schedule nothing writes the waits the critical path reads; no report.

    The README quotes this refusal.
    """
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root), "--plugins=core.*,-core.schedule")
    quoted = 'ERROR: plugin core.critical_path reads "waited_for", which no selected plugin writes'
    assert (code, out, err) == (1, "", quoted + "\n")
    assert quoted in (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert not _report_path(store).exists()


def test_a_corrupt_snippet_fails_the_command_and_names_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The store is broken and must be fixed or pruned; no report is written."""
    store = _store(tmp_path)
    build = store.find_build()
    assert build is not None
    victim = build.snippet_paths()[1]
    victim.write_text("{broken", encoding="utf-8")
    code, out, err = _analyze(capsys, "--store", str(store.root))
    assert (code, out) == (1, "")
    assert f"snippet file {victim}" in err
    assert not _report_path(store).exists()


_PROBE = """
from longpole.enriched import PluginNode

class Probe:
    id = "acme.probe"
    version = "1.0"
    api_version = 1
    reads = ("action", "acme.probe.thing", "ext:acme.probe")
    writes = ("acme.probe.thing", "ext:acme.probe", "section:acme.probe")

    def enrich(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_ext(action.id, {"seen": True})
        ctx.add_node(PluginNode(id="acme.probe.thing:1", type="acme.probe.thing", attrs={"n": 1}))
        return ()

    def analyze(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_section(
            {
                "ext": ctx.ext(action.id).get("acme.probe"),
                "things": [n.id for n in ctx.nodes("acme.probe.thing")],
                "bad": ctx.node("thing:1") is not None,
            },
            version=1,
        )
        return ()

PLUGIN = Probe()
"""

_BAD_TYPE = """
from longpole.enriched import PluginNode

class Bad:
    id = "acme.bad"
    version = "1.0"
    api_version = 1
    reads = ("action",)
    writes = ("ext:acme.bad", "section:acme.bad")

    def enrich(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_ext(action.id, {"seen": True})
        ctx.add_node(PluginNode(id="thing:1", type="thing", attrs={}))
        return ()

    def analyze(self, ctx):
        ctx.set_section({}, version=1)
        return ()

PLUGIN = Bad()
"""


def test_third_party_plugins_add_to_the_graph_and_a_refused_one_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A plugin's analyze reads what its enrich added; an unprefixed type fails only that plugin."""
    site = tmp_path / "site"
    install_plugin(site, monkeypatch, plugin_id="acme.probe", source=_PROBE)
    install_plugin(site, monkeypatch, plugin_id="acme.bad", source=_BAD_TYPE)
    store = _store(tmp_path)
    code, _, err = _analyze(capsys, "--store", str(store.root), "--plugins=core.*,acme.*")
    report = read_report(_report_path(store))
    assert code == 1
    assert "acme.bad failed" in err
    assert {s.id: s.status for s in report.plugins if s.id.startswith("acme.")} == {
        "acme.bad": "failed",
        "acme.probe": "ok",
    }
    assert "acme.bad" not in report.sections
    assert report.sections["acme.probe"].data == {
        "ext": {"seen": True},
        "things": ["acme.probe.thing:1"],
        "bad": False,
    }
    assert set(report.sections) == SECTIONS | {"acme.probe"}


def test_an_empty_store_gets_a_report_that_says_so_and_export_reads_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 0, reports/no-build/report.json with the warning and the hint, then export prints it."""
    store = tmp_path / "store"
    code, out, err = _analyze(capsys, "--store", str(store))
    path = store / "reports" / "no-build" / REPORT_FILE
    assert code == 0
    validate_report(path)
    report = read_report(path)
    assert report.header.build is None and report.header.key is None
    assert report.warnings == (f"no build recorded in {store}",)
    assert _summary(path)["hints"] == [core_summary.NO_BUILD_HINT]
    assert [s.status for s in report.plugins] == ["ok"] * len(report.plugins)
    assert "no build recorded" in out and f"wrote {path}" in err
    assert main(["export", "--store", str(store)]) == 0
    printed = " ".join(capsys.readouterr().out.split())  # the hint is wrapped to the terminal
    assert "no build recorded" in printed and "run cmake on it once" in printed
    trace, snapshot = tmp_path / "trace.json", tmp_path / "run.md"
    argv = ["export", "--store", str(store), "--perfetto", str(trace), "--markdown", str(snapshot)]
    assert main(argv) == 0
    assert json.loads(trace.read_text("utf-8"))["otherData"]["build"] is None
    assert snapshot.read_text("utf-8").startswith("## longpole: no build recorded")


def test_a_store_with_no_build_but_a_configure_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The callback ran, so the warning tells the case apart from a store that stayed empty."""
    store = _store(tmp_path, kinds=("configure", "test"))
    code, _, err = _analyze(capsys, "--store", str(store.root))
    report = read_report(store.report_path(None))
    assert code == 0
    assert report.warnings == (
        f"no build recorded in {store.root}; "
        "it holds other operations, such as a configure or a test run",
    )
    assert "it holds other operations" in err


def test_a_build_without_its_configure_gets_a_warning_and_the_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cause is named, the run has no targets, and the summary says what to do."""
    store = _store(tmp_path, kinds=("build",))
    code, out, _ = _analyze(capsys, "--store", str(store.root), "--output-format", "json")
    document = json.loads(out)
    assert code == 0
    assert any("not recorded: reconfigure once" in w for w in document["warnings"])
    assert document["sections"]["core.summary"]["data"]["hints"] == [core_summary.NO_CONFIGURE_HINT]
    assert document["sections"]["core.summary"]["data"]["slowest_targets"] == []


def test_a_second_analysis_replaces_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report of a build is one file; analyzing again overwrites it and leaves no litter."""
    store = _store(tmp_path)
    assert _analyze(capsys, "--store", str(store.root), "--top", "1")[0] == 0
    assert _analyze(capsys, "--store", str(store.root), "--top", "2")[0] == 0
    path = _report_path(store)
    assert [p.name for p in path.parent.iterdir()] == [REPORT_FILE]
    assert len(_summary(path)["slowest_targets"]) == 2


def test_an_unknown_build_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A reference that names no build is a one-line error, not a traceback."""
    store = _store(tmp_path)
    code, _, err = _analyze(capsys, "--store", str(store.root), "--build", "label:nope")
    assert code == 1 and "no build labelled 'nope'" in err
    code, _, err = _analyze(capsys, "--store", str(tmp_path / "empty"), "--build", "latest~1")
    assert code == 1 and "the store has only 0 build(s)" in err


@pytest.mark.cmake
@pytest.mark.slow
def test_real_chain_report_names_the_link_lines_in_the_critical_path(
    tmp_path: Path, chain: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """The chain runs link:a, gen_b.c, ..., link:b, gen_c.c; the two hand-overs name their lines."""
    store = tmp_path / "store"
    assert main(["enable", str(chain.build_dir), "--store", str(store)]) == 0
    chain.configure()
    chain.build()
    capsys.readouterr()
    code, out, _ = _analyze(capsys, "--store", str(store), "--output-format", "json")
    assert code == 0
    validate_report(_report_path(Store(store)))
    document = json.loads(out)
    chains = document["sections"]["core.critical_path"]["data"]["chains"]
    build = next(c for c in chains if c["session"] == "build")
    lines = {
        re.sub(r"::@[0-9a-f]+", "", link["action"]): [
            frame["line"] for frame in link["waited"]["at"]
        ]
        for link in build["links"]
        if link["waited"]
    }
    assert lines["custom:build:gen_b.c"] == [40]
    assert lines["custom:build:gen_c.c"] == [50]
    text_code, text, _ = _analyze(capsys, "--store", str(store))
    assert text_code == 0 and "CMakeLists.txt:40" in text and "CMakeLists.txt:50" in text
