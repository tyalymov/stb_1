"""``longpole analyze`` reads a build from the store, writes its report and prints it."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from longpole.cli import main
from longpole.core.analysis import schedule as core_schedule
from longpole.core.analysis import summary as core_summary
from longpole.report import REPORT_FILE, read_report
from longpole.store import Store
from tests.support.captures import START_MS, sample_pass
from tests.support.cmake import CMakeProject
from tests.support.plugins import install_plugin
from tests.support.reports import validate_report
from tests.support.text import normalize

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
    out = normalize(out)
    assert "slowest targets" in out and "critical path" in out
    assert f"build {build.name}" in out
    assert f"wrote {path}: 6 sections, 0 plugins not ok" in normalize(err)


def test_every_selected_plugin_with_the_enrich_hook_gets_one_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each enrich plugin is listed once; the core and the exporters are not listed."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=_PROBE)
    store = _store(tmp_path)
    assert _analyze(capsys, "--store", str(store.root), "--plugins=acme.probe")[0] == 0
    ids = [status.id for status in read_report(_report_path(store)).plugins]
    assert ids == ["acme.probe"]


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
    assert code == 1 and not out.strip()
    assert "--top must be at least 1" in normalize(err)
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
    assert code == 1 and not out.strip()
    assert "does not contain the source directory" in normalize(err)


def test_a_failed_core_step_stops_analyze_and_writes_no_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The core is not a plugin: its error is a bug of longpole, not a status in a report."""

    def boom(graph: object) -> tuple[str, ...]:
        raise RuntimeError("no schedule")

    monkeypatch.setattr(core_schedule, "add_waits", boom)
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root))
    assert code == 1 and not out.strip()
    assert normalize(err).endswith("ERROR: no schedule")
    assert not _report_path(store).exists()


def test_a_failed_plugin_is_the_only_not_ok_plugin_of_the_terminal_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The perfetto plugin does not draw the terminal, so it cannot add a failure of its own."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.boom", source=_BOOM)
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root), "--plugins=acme.boom")
    assert code == 1
    err = normalize(err)
    assert "slowest targets" in normalize(out)
    assert "acme.boom failed" in err and "core.perfetto" not in err
    assert "1 plugin not ok" in err
    assert set(read_report(_report_path(store)).sections) == SECTIONS
    validate_report(_report_path(store))


def test_the_core_needs_no_plugin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """With no plugin selected, the core alone writes every core section."""
    store = _store(tmp_path)
    code, _, err = _analyze(capsys, "--store", str(store.root), "--plugins=acme.none")
    assert code == 0, err
    report = read_report(_report_path(store))
    assert report.plugins == ()
    assert set(report.sections) == SECTIONS


def test_without_plugins_no_plugin_runs_or_draws(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--plugins is empty by default: an installed plugin, clang included, waits to be chosen.

    The plugin fails in both hooks, so had either run, the exit code would be 1.
    """
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.loud", source=_LOUD)
    store = _store(tmp_path)
    code, out, err = _analyze(capsys, "--store", str(store.root))
    assert code == 0, err
    assert "slowest targets" in normalize(out)
    assert read_report(_report_path(store)).plugins == ()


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
    assert code == 1 and not out.strip()
    assert f"snippet file {victim}" in normalize(err)
    assert not _report_path(store).exists()


_PROBE = """
from longpole.graphtypes import ResourceNode

class Probe:
    id = "acme.probe"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_ext(action.id, {"seen": True})
        ctx.add_node(ResourceNode(id="resource:acme.probe"))
        seen = ctx.ext(action.id, "acme.probe")
        return (f"saw {dict(seen)} and {[n.id for n in ctx.nodes('resource')]}",)

PLUGIN = Probe()
"""

_BAD_TYPE = """
from longpole.graphtypes import Reason

class Bad:
    id = "acme.bad"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        action = next(n for n in ctx.nodes("action") if n.kind == "compile")
        ctx.set_ext(action.id, {"seen": True})
        why = Reason(text="t", facts=(f"command:{action.commands[0]}",))
        ctx.add_edge("thing", action.id, action.id, origin="measured", reason=why)
        return ()

PLUGIN = Bad()
"""

_LOUD = """
class Loud:
    id = "acme.loud"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        raise RuntimeError("enrich ran")

    def export(self, ctx):
        raise RuntimeError("export ran")

PLUGIN = Loud()
"""

_BOOM = """
class Boom:
    id = "acme.boom"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        raise RuntimeError("boom")

PLUGIN = Boom()
"""


def test_third_party_plugins_add_to_the_graph_and_a_refused_one_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A plugin reads back what it added; a refused write fails only that plugin, whole."""
    site = tmp_path / "site"
    install_plugin(site, monkeypatch, plugin_id="acme.probe", source=_PROBE)
    install_plugin(site, monkeypatch, plugin_id="acme.bad", source=_BAD_TYPE)
    store = _store(tmp_path)
    code, _, err = _analyze(capsys, "--store", str(store.root), "--plugins=acme.*")
    report = read_report(_report_path(store))
    assert code == 1
    assert "acme.bad added an edge of type 'thing'" in normalize(err)
    assert {s.id: s.status for s in report.plugins if s.id.startswith("acme.")} == {
        "acme.bad": "failed",
        "acme.probe": "ok",
    }
    probe = next(s for s in report.plugins if s.id == "acme.probe")
    assert len(probe.warnings) == 1
    seen = normalize(probe.warnings[0])
    assert "{'seen': True}" in seen and "['resource:acme.probe']" in seen
    assert set(report.sections) == SECTIONS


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
    assert len(report.warnings) == 1
    assert f"no build recorded in {store}" in normalize(report.warnings[0])
    assert _summary(path)["hints"] == [core_summary.NO_BUILD_HINT]
    assert [s.status for s in report.plugins] == ["ok"] * len(report.plugins)
    assert "no build recorded" in normalize(out) and f"wrote {path}" in normalize(err)
    assert main(["export", "--store", str(store)]) == 0
    printed = normalize(capsys.readouterr().out)
    assert "no build recorded" in printed and "run cmake on it once" in printed
    trace, snapshot = tmp_path / "trace.json", tmp_path / "run.md"
    argv = ["export", "--store", str(store), "--perfetto", str(trace), "--markdown", str(snapshot)]
    assert main(argv) == 0
    assert json.loads(trace.read_text("utf-8"))["otherData"]["build"] is None
    assert normalize(snapshot.read_text("utf-8")).startswith("## longpole: no build recorded")


def test_a_store_with_no_build_but_a_configure_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The callback ran, so the warning tells the case apart from a store that stayed empty."""
    store = _store(tmp_path, kinds=("configure", "test"))
    code, _, err = _analyze(capsys, "--store", str(store.root))
    report = read_report(store.report_path(None))
    assert code == 0
    assert len(report.warnings) == 1
    assert "it holds other operations" in normalize(report.warnings[0])
    assert "it holds other operations" in normalize(err)


def test_a_build_without_its_configure_gets_a_warning_and_the_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cause is named, the run has no targets, and the summary says what to do."""
    store = _store(tmp_path, kinds=("build",))
    code, out, _ = _analyze(capsys, "--store", str(store.root), "--output-format", "json")
    document = json.loads(out)
    assert code == 0
    assert any("not recorded: reconfigure once" in normalize(w) for w in document["warnings"])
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
    assert code == 1 and "no build labelled 'nope'" in normalize(err)
    code, _, err = _analyze(capsys, "--store", str(tmp_path / "empty"), "--build", "latest~1")
    assert code == 1 and "the store has only 0 build(s)" in normalize(err)


@pytest.mark.cmake
@pytest.mark.slow
def test_a_parallel_build_overlaps_its_generators_and_its_chain_is_short(
    tmp_path: Path, fanout: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """Eight independent sleeps under eight jobs overlap, so the chain is one sleep long.

    The e2e matrix builds on one job, so this is the only check that overlap
    reaches core.utilization and the critical path.
    """
    store = tmp_path / "store"
    assert main(["enable", str(fanout.build_dir), "--store", str(store)]) == 0
    fanout.configure()
    fanout.build("--parallel", "8")
    capsys.readouterr()
    code, out, _ = _analyze(capsys, "--store", str(store), "--output-format", "json")
    assert code == 0
    validate_report(_report_path(Store(store)))
    data = {key: section["data"] for key, section in json.loads(out)["sections"].items()}
    (build_use,) = [u for u in data["core.utilization"]["sessions"] if u["kind"] == "build"]
    assert build_use["peak_parallelism"] >= 4
    assert build_use["average_parallelism"] > 1.5
    assert build_use["active_ms"] > 0
    build = next(c for c in data["core.critical_path"]["chains"] if c["session"] == "build")
    assert [link["kind"] for link in build["links"]] == ["custom", "compile", "link"]
    busy_ms = next(s for s in data["core.summary"]["sessions"] if s["kind"] == "build")["busy_ms"]
    assert build["lower_bound_ms"] < busy_ms / 2
    # At least the longest generator's 0.8 s sleep; each link may round up by 2 ms.
    assert 800 <= build["lower_bound_ms"] <= build["span_ms"] + 2 * len(build["links"])
