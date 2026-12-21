"""What an analyze plugin may read and write, and what happens when it fails."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

import pytest

from longpole.enriched import ActionNode, PluginNode, Reason
from longpole.model import PluginStatus
from longpole.paths import RootedPath
from longpole.plugins import core_actions
from longpole.plugins.api import AnalyzeContext, EnrichContext, Plugin
from longpole.report import Report
from longpole.run import Run
from tests.support.runs import HEADER, analysed, command, run_of, target


@dataclass
class Probe:
    """A plugin whose hooks are functions of the test; a missing body means no such hook."""

    id: str
    on_analyze: Callable[[AnalyzeContext], object] | None = None
    on_enrich: Callable[[EnrichContext], object] | None = None
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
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


def _run() -> Run:
    return run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        targets=[target("a::@1", "a")],
    )


def _analyze(*plugins: Plugin, top: int = 5) -> Report:
    return analysed(_run(), *plugins, top=top).report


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

    report = _analyze(
        Probe("acme.a", first, writes=("section:acme.a",)),
        Probe("acme.b", second, writes=("section:acme.b",)),
    )
    assert report.sections["acme.a"].version == 2
    assert report.sections["acme.a"].data == {"names": ["a", "b"]}
    assert report.sections["acme.b"].data == {"n": [1, None]}
    assert report.header == HEADER
    assert [s.status for s in report.plugins] == ["ok", "ok"]


def test_the_context_reads_the_graph_and_the_run() -> None:
    """Nodes, edges, ext, commands and the run are those the enrich hooks left."""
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

    reader = Probe(
        "acme.reader",
        analyze,
        on_enrich=enrich,
        reads=("action", "belongs_to", "ext:acme.reader"),
        writes=("ext:acme.reader",),
    )
    report = _analyze(core_actions.PLUGIN, reader, top=7)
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

    report = _analyze(Probe("acme.a", twice, writes=("section:acme.a",)))
    status = _status(report, "acme.a")
    assert status.status == "failed"
    assert "twice" in (status.message or "")
    assert report.sections == {}


@pytest.mark.parametrize("bad", [{"x": {1}}, object(), float("nan")])
def test_data_that_is_not_json_fails_the_plugin(bad: object) -> None:
    """The failure is where the plugin made the data, and no section is kept."""

    def set_bad(ctx: AnalyzeContext) -> None:
        ctx.set_section(bad, version=1)

    report = _analyze(Probe("acme.a", set_bad, writes=("section:acme.a",)))
    status = _status(report, "acme.a")
    assert status.status == "failed"
    assert "not JSON" in (status.message or "")
    assert report.sections == {}


def test_a_version_below_one_fails_the_plugin() -> None:
    """Section versions count from 1."""

    def zero(ctx: AnalyzeContext) -> None:
        ctx.set_section({}, version=0)

    probe = Probe("acme.a", zero, writes=("section:acme.a",))
    assert _status(_analyze(probe), "acme.a").status == "failed"


def test_a_failed_plugins_section_is_dropped_and_its_reader_skipped() -> None:
    """A later plugin never reads half of what a failed one wrote."""

    def writes_then_fails(ctx: AnalyzeContext) -> None:
        ctx.set_section({"half": True}, version=1)
        raise RuntimeError("boom")

    def never(ctx: AnalyzeContext) -> None:
        raise AssertionError("must not run")

    reader = Probe("acme.b", never, reads=("section:acme.a",), writes=("section:acme.b",))
    report = _analyze(Probe("acme.a", writes_then_fails, writes=("section:acme.a",)), reader)
    assert report.sections == {}
    assert [(s.id, s.status, s.message) for s in report.plugins] == [
        ("acme.a", "failed", "RuntimeError: boom"),
        ("acme.b", "skipped", 'needs "section:acme.a" from acme.a, which failed'),
    ]
    assert reader.calls == []


def test_section_reads_what_an_earlier_analyzer_wrote() -> None:
    """The writer of a section runs first, whatever the ids, and its section is there to read."""
    seen: list[tuple[int, object] | None] = []

    def writes(ctx: AnalyzeContext) -> None:
        ctx.set_section({"n": 3}, version=4)

    def reads(ctx: AnalyzeContext) -> None:
        found = ctx.section("acme.b")
        seen.append(None if found is None else (found.version, found.data))

    _analyze(
        Probe("acme.a", reads, reads=("section:acme.b",)),
        Probe("acme.b", writes, writes=("section:acme.b",)),
    )
    assert seen == [(4, {"n": 3})]


def _thing(plugin_id: str) -> Callable[[EnrichContext], None]:
    """An enrich body that adds one node of the plugin's own type ``<id>.n``."""

    def body(ctx: EnrichContext) -> None:
        ctx.add_node(PluginNode(id=f"{plugin_id}.n:1", type=f"{plugin_id}.n", attrs={}))

    return body


def _boom(ctx: EnrichContext) -> None:
    raise RuntimeError("no graph")


def _never(ctx: AnalyzeContext) -> None:
    raise AssertionError("must not run")


def test_a_reader_of_what_a_failed_enrich_wrote_is_skipped_naming_the_type() -> None:
    """The skip names the type, the writer and that it failed."""
    broken = Probe("acme.graph", on_enrich=_boom, writes=("acme.graph.n",))
    dependent = Probe("acme.use", _never, reads=("acme.graph.n",), writes=("section:acme.use",))
    report = _analyze(broken, dependent)
    status = _status(report, "acme.use")
    assert (status.status, status.message) == (
        "skipped",
        'needs "acme.graph.n" from acme.graph, which failed',
    )
    assert dependent.calls == []


def test_a_skip_goes_down_the_chain_and_names_the_root_failure() -> None:
    """A skipped plugin wrote nothing, so its readers are skipped too, naming the first failure."""
    root = Probe("acme.a", on_enrich=_boom, writes=("acme.a.n",))
    middle = Probe("acme.b", on_enrich=_thing("acme.b"), reads=("acme.a.n",), writes=("acme.b.n",))
    last = Probe("acme.c", _never, reads=("acme.b.n",), writes=("section:acme.c",))
    report = _analyze(root, middle, last)
    assert [(s.id, s.status, s.message) for s in report.plugins] == [
        ("acme.a", "failed", "RuntimeError: no graph"),
        ("acme.b", "skipped", 'needs "acme.a.n" from acme.a, which failed'),
        (
            "acme.c",
            "skipped",
            'needs "acme.b.n" from acme.b, which was skipped because acme.a failed',
        ),
    ]
    assert middle.calls == [] and last.calls == []


def test_one_failed_writer_of_a_type_skips_its_readers_though_another_ended_ok() -> None:
    """Part of the type is missing, so a reader would see an incomplete graph."""
    reason = Reason(text="because", facts=("command:build:1",))

    def fine(ctx: EnrichContext) -> None:
        compile_ = ctx.nodes("action")[0].id
        ctx.add_edge(
            "reads",
            ctx.file(RootedPath(root="build", path="x.h")),
            compile_,
            origin="measured",
            reason=reason,
        )

    good = Probe("acme.good", on_enrich=fine, reads=("action",), writes=("file", "reads"))
    bad = Probe("acme.bad", on_enrich=_boom, writes=("reads",))
    reader = Probe("acme.reader", _never, reads=("reads",), writes=("section:acme.reader",))
    report = _analyze(core_actions.PLUGIN, good, bad, reader)
    assert _status(report, "acme.good").status == "ok"
    assert _status(report, "acme.reader").message == 'needs "reads" from acme.bad, which failed'


def test_a_direct_failure_is_named_before_a_skip() -> None:
    """Of two missing types, the one whose writer failed itself is named, whatever the names."""
    first = Probe("acme.a", on_enrich=_boom, writes=("acme.a.n",))
    skipped = Probe("acme.b", on_enrich=_thing("acme.b"), reads=("acme.a.n",), writes=("acme.b.n",))
    failed = Probe("acme.c", on_enrich=_boom, writes=("acme.c.z",))
    reader = Probe("acme.d", _never, reads=("acme.b.n", "acme.c.z"), writes=("section:acme.d",))
    report = _analyze(first, skipped, failed, reader)
    assert _status(report, "acme.d").message == 'needs "acme.c.z" from acme.c, which failed'


def test_a_plugins_own_enrich_failure_skips_its_analyze_hook_and_is_reported_once() -> None:
    """The analyze hook would build on a graph without the plugin's part; one failed status."""
    calls: list[str] = []

    def analyze(ctx: AnalyzeContext) -> None:
        calls.append("analyze")
        ctx.set_section({}, version=1)

    both = Probe("acme.both", analyze, on_enrich=_boom, writes=("section:acme.both",))
    report = _analyze(both)
    assert calls == []
    assert "acme.both" not in report.sections
    assert [(s.id, s.status, s.message) for s in report.plugins] == [
        ("acme.both", "failed", "RuntimeError: no graph")
    ]


def test_a_failed_analyze_hook_keeps_the_plugins_graph_and_loses_only_its_section() -> None:
    """Its part of the graph was read by later enrich hooks already; only the section is gone."""

    def fails(ctx: AnalyzeContext) -> None:
        raise RuntimeError("no section")

    def reads_both(ctx: AnalyzeContext) -> None:
        ctx.set_section({"n": len(ctx.nodes("acme.a.n"))}, version=1)

    plugin = Probe(
        "acme.a", fails, on_enrich=_thing("acme.a"), writes=("acme.a.n", "section:acme.a")
    )
    graph_reader = Probe("acme.b", reads_both, reads=("acme.a.n",), writes=("section:acme.b",))
    section_reader = Probe("acme.c", _never, reads=("section:acme.a",), writes=("section:acme.c",))
    report = _analyze(plugin, graph_reader, section_reader)
    assert report.sections["acme.b"].data == {"n": 1}
    assert _status(report, "acme.c").message == 'needs "section:acme.a" from acme.a, which failed'


def test_a_plugin_with_both_hooks_gets_one_status_with_its_warnings_joined() -> None:
    """One status per plugin: ok in both stages is ok, with both stages' warnings in order."""

    def enrich(ctx: EnrichContext) -> tuple[str, ...]:
        return ("from enrich",)

    def analyze(ctx: AnalyzeContext) -> tuple[str, ...]:
        ctx.set_section({}, version=1)
        return ("from analyze",)

    both = Probe("acme.both", analyze, on_enrich=enrich, writes=("section:acme.both",))
    (status,) = _analyze(both).plugins
    assert (status.status, status.warnings) == ("ok", ("from enrich", "from analyze"))
