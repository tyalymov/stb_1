"""What an analyze plugin may read and write, and what happens when it fails."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import pytest

from longpole.analyze import analyze_run
from longpole.enrich import enrich_run
from longpole.enriched import ActionNode, Enriched
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import ENRICH, AnalyzeContext, EnrichContext, Plugin
from longpole.report import Report
from tests.support.reports import header_of
from tests.support.runs import command, run_of, target


@dataclass
class Probe:
    """A plugin whose hooks are functions of the test; a missing body means no such hook."""

    id: str
    on_analyze: Callable[[AnalyzeContext], object] | None = None
    on_enrich: Callable[[EnrichContext], object] | None = None
    requires: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1
    calls: list[str] = field(default_factory=lambda: [])

    def __getattr__(self, name: str) -> Callable[..., tuple[str, ...]]:
        """Offer a hook only when its body is set, since a hook is detected by its name."""
        body = {"analyze": self.on_analyze, "enrich": self.on_enrich}.get(name)
        if body is None:
            raise AttributeError(name)

        def hook(ctx: object) -> tuple[str, ...]:
            self.calls.append(name)
            result = cast("Callable[[object], object]", body)(ctx)
            return cast("tuple[str, ...]", result) if result is not None else ()

        return hook


def _enriched(*plugins: Plugin) -> Enriched:
    run = run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        targets=[target("a::@1", "a")],
    )
    return enrich_run(run, plugins, store_root=Path("/nowhere"))


def _analyze(enriched: Enriched, *plugins: Plugin) -> Report:
    return analyze_run(enriched, engine.order(plugins), top=5, header=header_of(enriched.run))


def _status(report: Report, plugin_id: str) -> PluginStatus:
    return next(s for s in report.plugins if s.id == plugin_id)


def test_a_plugin_writes_a_section_from_a_dataclass_or_plain_json() -> None:
    """A dataclass becomes its fields; the version is the plugin's own."""

    @dataclass(frozen=True)
    class Data:
        names: tuple[str, ...]

    def first(ctx: AnalyzeContext) -> None:
        ctx.set_section(Data(names=("a", "b")), version=2)

    def second(ctx: AnalyzeContext) -> None:
        ctx.set_section({"n": [1, None]}, version=1)

    report = _analyze(_enriched(), Probe("acme.a", first), Probe("acme.b", second))
    assert report.sections["acme.a"].version == 2
    assert report.sections["acme.a"].data == {"names": ["a", "b"]}
    assert report.sections["acme.b"].data == {"n": [1, None]}
    assert report.header == header_of(_enriched().run)
    assert [s.status for s in report.plugins] == ["ok", "ok"]


def test_the_context_reads_the_graph_and_the_run() -> None:
    """Nodes, edges, ext, commands and the run are those enrich left."""
    seen: dict[str, object] = {}

    def enrich(ctx: EnrichContext) -> None:
        link = next(
            a for a in ctx.nodes("action") if isinstance(a, ActionNode) and a.kind == "link"
        )
        seen["link"] = link.id
        ctx.set_ext(link.id, {"hot": True})

    def analyze(ctx: AnalyzeContext) -> None:
        actions = ctx.nodes("action")
        seen["kinds"] = sorted(cast(ActionNode, a).kind for a in actions)
        link = next(a for a in actions if cast(ActionNode, a).kind == "link")
        seen["ext"] = dict(ctx.ext(link.id))
        seen["node"] = ctx.node(link.id)
        seen["missing"] = ctx.node("nope")
        seen["belongs"] = [e.target for e in ctx.edges("belongs_to", source=link.id)]
        seen["command"] = ctx.command("build:2").role
        seen["top"] = ctx.top
        seen["run"] = ([c.id for c in ctx.run.commands], [t.name for t in ctx.run.targets.nodes])
        with pytest.raises(KeyError):
            ctx.command("build:99")
        with pytest.raises(KeyError):
            ctx.ext("nope")

    core = engine.select("core.cmake,core.actions", ENRICH)
    reader = Probe("acme.reader", on_enrich=enrich, requires=("core.actions",))
    enriched = _enriched(*engine.order([*core, reader]))
    # The analyzer sees what the file holds, so read it back the way analyze does.
    reader.on_analyze = analyze
    report = analyze_run(
        enriched, engine.order([*core, reader]), top=7, header=header_of(enriched.run)
    )
    assert _status(report, "acme.reader").status == "ok", _status(report, "acme.reader")
    assert seen["kinds"] == ["compile", "link"]
    assert seen["ext"] == {"acme.reader": {"hot": True}}
    assert seen["node"] is not None and seen["missing"] is None
    assert seen["belongs"] == ["target:a::@1"]
    assert (seen["command"], seen["top"]) == ("link", 7)
    assert seen["run"] == (["build:1", "build:2"], ["a"])


def test_setting_a_section_twice_is_refused() -> None:
    """One plugin, one section; the second call fails the plugin and drops the first."""

    def twice(ctx: AnalyzeContext) -> None:
        ctx.set_section({"a": 1}, version=1)
        ctx.set_section({"a": 2}, version=1)

    report = _analyze(_enriched(), Probe("acme.a", twice))
    status = _status(report, "acme.a")
    assert status.status == "failed"
    assert "twice" in (status.message or "")
    assert report.sections == {}


@pytest.mark.parametrize("bad", [{"x": {1}}, object(), float("nan")])
def test_data_that_is_not_json_fails_the_plugin(bad: object) -> None:
    """The failure is where the plugin made the data, and no section is kept."""

    def set_bad(ctx: AnalyzeContext) -> None:
        ctx.set_section(bad, version=1)

    report = _analyze(_enriched(), Probe("acme.a", set_bad))
    status = _status(report, "acme.a")
    assert status.status == "failed"
    assert "not JSON" in (status.message or "")
    assert report.sections == {}


def test_a_version_below_one_fails_the_plugin() -> None:
    """Section versions count from 1."""

    def zero(ctx: AnalyzeContext) -> None:
        ctx.set_section({}, version=0)

    assert _status(_analyze(_enriched(), Probe("acme.a", zero)), "acme.a").status == "failed"


def test_a_failed_plugins_section_is_discarded_before_the_next_plugin_runs() -> None:
    """A later plugin never reads half of what a failed one wrote."""
    seen: list[object] = []

    def writes_then_fails(ctx: AnalyzeContext) -> None:
        ctx.set_section({"half": True}, version=1)
        raise RuntimeError("boom")

    def reads(ctx: AnalyzeContext) -> None:
        seen.append(ctx.section("acme.a"))
        ctx.set_section({}, version=1)

    report = _analyze(_enriched(), Probe("acme.a", writes_then_fails), Probe("acme.b", reads))
    assert seen == [None]
    assert sorted(report.sections) == ["acme.b"]
    assert _status(report, "acme.a").status == "failed"


def test_section_reads_what_an_earlier_analyzer_wrote() -> None:
    """A required plugin runs first, and its section is there to read."""
    seen: list[tuple[int, object] | None] = []

    def writes(ctx: AnalyzeContext) -> None:
        ctx.set_section({"n": 3}, version=4)

    def reads(ctx: AnalyzeContext) -> None:
        found = ctx.section("acme.a")
        seen.append(None if found is None else (found.version, found.data))
        seen.append(None if ctx.section("acme.other") is None else (0, 0))

    _analyze(_enriched(), Probe("acme.b", reads, requires=("acme.a",)), Probe("acme.a", writes))
    assert seen == [(4, {"n": 3}), None]


def test_a_plugin_that_failed_in_enrich_skips_its_dependent() -> None:
    """The enrich file's statuses seed the skip rule."""

    def boom(ctx: EnrichContext) -> None:
        raise RuntimeError("no graph")

    def never(ctx: AnalyzeContext) -> None:
        raise AssertionError("must not run")

    broken = Probe("acme.graph", on_enrich=boom)
    dependent = Probe("acme.use", never, requires=("acme.graph",))
    report = _analyze(_enriched(broken), broken, dependent)
    status = _status(report, "acme.use")
    assert (status.status, status.message) == (
        "skipped",
        "needs acme.graph, which failed in an earlier stage",
    )
    assert dependent.calls == []


def test_a_plugin_that_enrich_did_not_run_skips_its_dependent() -> None:
    """Enriched without a plugin, analyzed with it: what it would have added is missing."""

    def add(ctx: EnrichContext) -> None:
        assert ctx.plugin_id

    def never(ctx: AnalyzeContext) -> None:
        raise AssertionError("must not run")

    absent = Probe("acme.graph", on_enrich=add)
    dependent = Probe("acme.use", never, requires=("acme.graph",))
    report = _analyze(_enriched(), absent, dependent)
    status = _status(report, "acme.use")
    assert (status.status, status.message) == (
        "skipped",
        "needs acme.graph, which has no record in an earlier stage",
    )


def test_a_plugins_own_enrich_failure_skips_its_analyze_hook_and_is_reported_once() -> None:
    """The analyze hook would build on a graph without the plugin's part; one failed status."""
    calls: list[str] = []

    def boom(ctx: EnrichContext) -> None:
        raise RuntimeError("no graph")

    def analyze(ctx: AnalyzeContext) -> None:
        calls.append("analyze")
        ctx.set_section({}, version=1)

    both = Probe("acme.both", analyze, on_enrich=boom)
    report = _analyze(_enriched(both), both)
    assert calls == []
    assert "acme.both" not in report.sections
    assert [(s.id, s.status, s.message) for s in report.plugins] == [
        ("acme.both", "failed", "RuntimeError: no graph")
    ]


def test_a_plugin_with_both_hooks_gets_its_times_added_and_its_warnings_joined() -> None:
    """One status per plugin: ok in both stages is ok, with both stages' warnings in order."""

    def enrich(ctx: EnrichContext) -> tuple[str, ...]:
        return ("from enrich",)

    def analyze(ctx: AnalyzeContext) -> tuple[str, ...]:
        ctx.set_section({}, version=1)
        return ("from analyze",)

    both = Probe("acme.both", analyze, on_enrich=enrich)
    enriched = _enriched(both)
    report = _analyze(enriched, both)
    (status,) = report.plugins
    (enriched_status,) = enriched.plugins
    assert (status.status, status.warnings) == ("ok", ("from enrich", "from analyze"))
    assert status.elapsed_ms >= enriched_status.elapsed_ms


def test_prior_states_take_the_worst_outcome_and_know_only_what_was_recorded() -> None:
    """Failed beats skipped beats ok, across stages; a plugin in no table is not there."""
    ok = PluginStatus(id="a", version="1", status="ok", elapsed_ms=0)
    failed = PluginStatus(id="b", version="1", status="failed", elapsed_ms=0)
    skipped = PluginStatus(id="b", version="1", status="skipped", elapsed_ms=0)
    states = engine.prior_states([ok, failed], [skipped])
    assert states == {"a": "ok", "b": "failed"}
