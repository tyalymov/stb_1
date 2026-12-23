"""What a plugin may read and write through its context, and what is removed when it fails."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import cast

import pytest

from longpole.errors import PluginError
from longpole.graphtypes import (
    ActionNode,
    Edge,
    FileNode,
    PluginNode,
    Reason,
    compile_id,
    file_node_id,
    link_id,
)
from longpole.model import PluginStatus
from longpole.paths import PathRoots, RootedPath
from longpole.plugins.api import AnalyzeContext, Plugin
from longpole.report import Report, Section
from longpole.run import (
    Command,
    Output,
    Run,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
)
from tests.support.plugins import Probe
from tests.support.runs import HEADER, Analysed, analysed, command, plugin_statuses, run_of, target

OBJ = RootedPath(root="build", path="a.o")
LIB = RootedPath(root="build", path="liba.a")
GEN = RootedPath(root="build", path="gen.c")
SRC = RootedPath(root="source", path="a.c")


def _command(id_: str, start: int, duration: int, *outputs: Output) -> Command:
    return Command(
        id=id_,
        session="build",
        role="compile",
        command_line=None,
        argv=None,
        working_dir=RootedPath(root="build", path="."),
        result=0,
        start_ms=start,
        duration_ms=duration,
        outputs=outputs,
        target=None,
        source=None,
        language=None,
        config=None,
        test_name=None,
        metrics=None,
        host_load=None,
        extra={},
    )


def _run() -> Run:
    """Two commands writing ``liba.a``, the later-ending one with the size that counts.

    The compiles name no target and the target lists no artifact, so the core
    adds nothing to the graph and each test sees only what its plugins add.
    """
    target = Target(
        id="a::@1",
        name="a",
        type="STATIC_LIBRARY",
        imported=False,
        labels=(),
        defined_at=(),
        artifacts=(),
        sources=(Source(path=GEN, generated=True, language="C"),),
    )
    return Run(
        header=HEADER,
        roots=PathRoots(source=("/s",), build=("/b",)),
        sessions=(),
        targets=TargetGraph(
            nodes=(target,),
            edges=(
                TargetEdge(
                    kind="links", target="a::@1", dependency=None, fragment="-lm", backtrace=()
                ),
            ),
        ),
        commands=(
            _command("build:0", 0, 10, Output(path=OBJ, size=5)),
            _command("build:1", 10, 10, Output(path=LIB, size=100)),
            _command("build:2", 30, 10, Output(path=LIB, size=120)),
            _command("build:3", 5, 1, Output(path=GEN, size=7)),
        ),
        tests=(),
        warnings=(),
    )


def _compiled() -> Run:
    """A compile and a link of one target, for ``core.execution_graph`` to make actions of."""
    return run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        targets=[target("a::@1", "a")],
    )


def _analyze(*plugins: Plugin, run: Run | None = None, top: int = 5) -> Analysed:
    return analysed(run or _run(), *plugins, top=top)


def _reason(*facts: str) -> Reason:
    return Reason(text="because", facts=facts or ("command:build:0",))


def _link(ctx: AnalyzeContext) -> str:
    action = ActionNode(
        id=link_id("a::@1"),
        kind="link",
        session="build",
        commands=("build:1",),
        source=None,
        language=None,
        outputs=(LIB,),
        test=None,
        config=None,
        passed=None,
    )
    ctx.add_node(action)
    return action.id


def _sections(report: Report) -> dict[str, Section]:
    """The sections the plugins wrote, the core's left out."""
    return {k: v for k, v in report.sections.items() if not k.startswith("core.")}


def _status(result: Analysed, plugin_id: str) -> PluginStatus:
    return next(s for s in plugin_statuses(result.report) if s.id == plugin_id)


def test_a_plugin_reads_the_run_it_is_given_with_roots_that_never_resolve() -> None:
    """The run is the one given, except that its roots never ask the file system.

    The report has a status for each plugin given, and no other.
    """
    seen: list[Run] = []

    def body(ctx: AnalyzeContext) -> None:
        seen.append(ctx.run)

    result = _analyze(Probe("acme.a", body))
    given = _run()
    assert seen == [replace(given, roots=replace(given.roots, resolve=False))]
    assert [s.id for s in plugin_statuses(result.report)] == ["acme.a"]


def test_file_and_target_nodes_are_derived_from_the_run_and_the_same_for_everyone() -> None:
    """Size is the last writer's; a written file and a generated source count as generated."""
    seen: dict[str, object] = {}

    def first(ctx: AnalyzeContext) -> None:
        seen["lib"] = ctx.file(LIB)
        seen["again"] = ctx.file(LIB)
        seen["target"] = ctx.target("a::@1")
        seen["src"] = ctx.file(SRC)
        seen["gen"] = ctx.file(GEN)

    def second(ctx: AnalyzeContext) -> None:
        seen["other"] = ctx.file(LIB)

    result = _analyze(
        Probe("acme.a", first, writes=("file", "target")),
        Probe("acme.b", second, writes=("file",)),
    )
    entries = {e.node.id: e for e in result.graph.nodes}
    files = {i: e.node for i, e in entries.items() if isinstance(e.node, FileNode)}
    assert seen["lib"] == seen["again"] == seen["other"] == file_node_id(LIB)
    assert entries[file_node_id(LIB)].by == "acme.a"
    assert (files[file_node_id(LIB)].size, files[file_node_id(LIB)].generated) == (120, True)
    assert (files[file_node_id(SRC)].size, files[file_node_id(SRC)].generated) == (None, False)
    assert files[file_node_id(GEN)].generated is True
    assert entries["target:a::@1"].by == "acme.a"


def test_an_unknown_target_is_a_value_error() -> None:
    """The File API id must be one of the run's."""

    def body(ctx: AnalyzeContext) -> None:
        ctx.target("nope::@9")

    result = _analyze(Probe("acme.a", body, writes=("target",)))
    assert _status(result, "acme.a").status == "failed"
    assert "unknown target" in (_status(result, "acme.a").message or "")


def test_an_edge_records_origin_reason_author_and_a_plugin_can_add_its_own_type() -> None:
    """Facts of every kind resolve; the edge keeps its reason as given."""

    def body(ctx: AnalyzeContext) -> None:
        link = _link(ctx)
        out = ctx.file(LIB)
        ctx.add_edge("writes", link, out, origin="measured", reason=_reason("command:build:1"))
        ctx.add_edge(
            "acme.a.cites",
            link,
            ctx.target("a::@1"),
            origin="modeled",
            reason=_reason("target:a::@1", "target_edge:0"),
        )

    writes = ("action", "file", "target", "writes", "acme.a.cites")
    result = _analyze(Probe("acme.a", body, writes=writes))
    assert _status(result, "acme.a").status == "ok"
    kinds = {e.edge.type: e for e in result.graph.edges}
    assert kinds["writes"].edge.origin == "measured"
    assert kinds["writes"].by == "acme.a"
    assert kinds["acme.a.cites"].edge.reason.facts[1] == "target_edge:0"


def test_set_ext_touches_only_the_plugins_own_key() -> None:
    """Two plugins write on one node and one edge; each entry stays its own."""

    def first(ctx: AnalyzeContext) -> None:
        link = _link(ctx)
        edge = ctx.add_edge(
            "writes", link, ctx.file(LIB), origin="measured", reason=_reason("command:build:1")
        )
        ctx.set_ext(link, {"n": 1})
        ctx.set_ext(edge, {"m": 1})

    def second(ctx: AnalyzeContext) -> None:
        link = link_id("a::@1")
        edge = ctx.edges("writes")[0]
        ctx.set_ext(link, {"n": 2})
        ctx.set_ext(edge, {"m": 2})
        assert (ctx.ext(link, "acme.a"), ctx.ext(link, "acme.b")) == ({"n": 1}, {"n": 2})
        ctx.set_ext(link, {"n": 3})

    result = _analyze(
        Probe("acme.a", first, writes=("action", "file", "writes", "ext:acme.a")),
        Probe(
            "acme.b",
            second,
            reads=("action", "writes", "ext:acme.a", "ext:acme.b"),
            writes=("ext:acme.b",),
        ),
    )
    node = next(e for e in result.graph.nodes if e.node.id == link_id("a::@1"))
    assert node.ext == {"acme.a": {"n": 1}, "acme.b": {"n": 3}}
    assert result.graph.edges[0].ext == {"acme.a": {"m": 1}, "acme.b": {"m": 2}}


def test_ext_that_json_cannot_hold_and_unknown_elements_are_refused() -> None:
    """The failure belongs to the plugin that wrote it."""

    def body(ctx: AnalyzeContext) -> None:
        link = _link(ctx)
        with pytest.raises(ValueError, match="not JSON"):
            ctx.set_ext(link, {"x": object()})
        with pytest.raises(KeyError):
            ctx.set_ext("action:missing", {})

    probe = Probe("acme.a", body, writes=("action", "ext:acme.a"))
    assert _status(_analyze(probe), "acme.a").status == "ok"


def _core_type(ctx: AnalyzeContext) -> None:
    ctx.add_node(PluginNode(id="file:x", type="file", attrs={}))


def _bad_id(ctx: AnalyzeContext) -> None:
    ctx.add_node(PluginNode(id="x:1", type="acme.a.t", attrs={}))


def _twice(ctx: AnalyzeContext) -> None:
    _link(ctx)
    _link(ctx)


@pytest.mark.parametrize("add", [_core_type, _bad_id, _twice])
def test_nodes_with_the_wrong_type_or_id_are_refused(add: Callable[[AnalyzeContext], None]) -> None:
    """A plugin node has the plugin's own type and an id that starts with it; ids are unique.

    Declaring a core type in ``writes`` does not make a plugin node of that type.
    """

    def body(ctx: AnalyzeContext) -> None:
        with pytest.raises(PluginError):
            add(ctx)

    probe = Probe("acme.a", body, writes=("action", "file", "acme.a.t"))
    assert _status(_analyze(probe), "acme.a").status == "ok"


def test_a_prefixed_node_type_is_accepted() -> None:
    """``<plugin id>.<name>`` with an id that starts ``<type>:``."""

    def body(ctx: AnalyzeContext) -> None:
        ctx.add_node(PluginNode(id="acme.a.thing:1", type="acme.a.thing", attrs={"k": 1}))

    result = _analyze(Probe("acme.a", body, writes=("acme.a.thing",)))
    assert result.graph.nodes[0].node.id == "acme.a.thing:1"


def test_an_action_must_say_its_kind_and_name_real_commands() -> None:
    """The id starts with the kind; commands are ids of the run."""

    def body(ctx: AnalyzeContext) -> None:
        good = ActionNode(
            id="compile:x",
            kind="compile",
            session="build",
            commands=("build:0",),
            source=None,
            language=None,
            outputs=(),
            test=None,
            config=None,
            passed=None,
        )
        with pytest.raises(PluginError, match="its kind"):
            ctx.add_node(replace(good, id="x:1"))
        with pytest.raises(PluginError, match="unknown commands"):
            ctx.add_node(replace(good, commands=("build:99",)))
        ctx.add_node(good)
        assert compile_id("a::@1", SRC).startswith("compile:")

    assert _status(_analyze(Probe("acme.a", body, writes=("action",))), "acme.a").status == "ok"


def test_edges_that_break_the_rules_are_refused() -> None:
    """Missing end, a node type, bad origin, no facts, unresolved fact, duplicate.

    ``action`` may be declared in ``writes``, but it is not an edge type.
    """

    def body(ctx: AnalyzeContext) -> None:
        link = _link(ctx)
        out = ctx.file(LIB)
        good = _reason("command:build:1")
        with pytest.raises(PluginError, match="unknown node"):
            ctx.add_edge("writes", link, "file:nope", origin="measured", reason=good)
        with pytest.raises(PluginError, match="its own types"):
            ctx.add_edge("action", link, out, origin="measured", reason=good)
        with pytest.raises(PluginError, match="origin"):
            ctx.add_edge("writes", link, out, origin="guessed", reason=good)  # type: ignore[arg-type]
        with pytest.raises(PluginError, match="no facts"):
            ctx.add_edge("writes", link, out, origin="measured", reason=Reason(text="t", facts=()))
        for fact in ("command:build:99", "target_edge:5", "test:t", "session:build", "nonsense"):
            with pytest.raises(PluginError, match="not in the run"):
                ctx.add_edge("writes", link, out, origin="measured", reason=_reason(fact))
        ctx.add_edge("writes", link, out, origin="measured", reason=good)
        with pytest.raises(PluginError, match="twice"):
            ctx.add_edge("writes", link, out, origin="matched", reason=good)

    probe = Probe("acme.a", body, writes=("action", "file", "writes"))
    assert _status(_analyze(probe), "acme.a").status == "ok"


def test_queries_see_what_earlier_plugins_added() -> None:
    """``node``, ``nodes`` and ``edges`` take a type and filter by source and target."""
    seen: dict[str, int] = {}

    def first(ctx: AnalyzeContext) -> None:
        link = _link(ctx)
        ctx.add_edge(
            "writes", link, ctx.file(LIB), origin="measured", reason=_reason("command:build:1")
        )

    def second(ctx: AnalyzeContext) -> None:
        seen["actions"] = len(ctx.nodes("action"))
        seen["files"] = len(ctx.nodes("file"))
        seen["writes"] = len(ctx.edges("writes", source=link_id("a::@1")))
        seen["none"] = len(ctx.edges("reads"))
        seen["into"] = len(ctx.edges("writes", target=file_node_id(LIB)))
        seen["unknown"] = len(ctx.edges("writes", source="nope")) + len(
            ctx.edges("writes", target="nope")
        )
        assert ctx.node(link_id("z::@1")) is None
        assert ctx.node(link_id("a::@1")) is not None

    result = _analyze(
        Probe("acme.a", first, writes=("action", "file", "writes", "reads")),
        Probe("acme.b", second, reads=("action", "file", "writes", "reads")),
    )
    assert _status(result, "acme.b").status == "ok"
    assert seen == {
        "actions": 1,
        "files": 1,
        "writes": 1,
        "none": 0,
        "into": 1,
        "unknown": 0,
    }


def test_a_failing_plugin_leaves_no_nodes_edges_ext_or_section_but_others_stay() -> None:
    """Its additions go, including its ext on nodes made by others, and the others go on."""

    def good(ctx: AnalyzeContext) -> None:
        _link(ctx)
        ctx.set_ext(link_id("a::@1"), {"keep": 1})

    def bad(ctx: AnalyzeContext) -> None:
        link = link_id("a::@1")
        out = ctx.file(LIB)
        ctx.add_node(PluginNode(id="acme.bad.t:1", type="acme.bad.t", attrs={}))
        ctx.add_edge("writes", link, out, origin="measured", reason=_reason("command:build:1"))
        ctx.set_ext(link, {"lost": 1})
        ctx.set_section({"lost": 1}, version=1)
        raise RuntimeError("boom")

    result = _analyze(
        Probe("acme.a", good, writes=("action", "ext:acme.a")),
        Probe(
            "acme.bad",
            bad,
            reads=("action",),
            writes=("file", "writes", "acme.bad.t", "ext:acme.bad", "section:acme.bad"),
        ),
    )
    assert _status(result, "acme.bad").status == "failed"
    assert _status(result, "acme.a").status == "ok"
    assert [e.node.id for e in result.graph.nodes] == [link_id("a::@1")]
    assert result.graph.edges == ()
    assert result.graph.nodes[0].ext == {"acme.a": {"keep": 1}}
    assert _sections(result.report) == {}


def test_a_node_a_failed_plugin_made_is_made_again_by_the_next_plugin_that_asks() -> None:
    """The failed plugin's file node is gone, so a later plugin makes it anew and is its author."""

    def fails(ctx: AnalyzeContext) -> None:
        ctx.file(LIB)
        raise RuntimeError("boom")

    def makes(ctx: AnalyzeContext) -> None:
        ctx.file(LIB)

    result = _analyze(
        Probe("acme.a", fails, writes=("file",)),
        Probe("acme.b", makes, writes=("file",)),
    )
    assert _status(result, "acme.a").status == "failed"
    assert [(e.node.id, e.by) for e in result.graph.nodes] == [("file:build:liba.a", "acme.b")]


def test_a_hook_that_returns_the_wrong_thing_is_a_failure_and_is_discarded() -> None:
    """The engine finds it only after the hook ran; the graph is cleaned all the same."""

    def body(ctx: AnalyzeContext) -> object:
        _link(ctx)
        return "not a tuple"

    result = _analyze(Probe("acme.a", body, writes=("action",)))
    status = _status(result, "acme.a")
    assert (status.status, status.message) == (
        "failed",
        "TypeError: analyze hook returned str, not a tuple of warnings",
    )
    assert result.graph.nodes == ()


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
    ).report
    assert report.sections["acme.a"].version == 2
    assert report.sections["acme.a"].data == {"names": ["a", "b"]}
    assert report.sections["acme.b"].data == {"n": [1, None]}
    assert report.header == HEADER
    assert [s.status for s in plugin_statuses(report)] == ["ok", "ok"]


def test_one_hook_adds_to_the_graph_and_reads_it_back_with_the_run() -> None:
    """Nodes, edges, ext and commands of the graph, its own additions included, and ``top``."""
    seen: dict[str, object] = {}

    def body(ctx: AnalyzeContext) -> None:
        actions = ctx.nodes("action")
        seen["kinds"] = sorted(cast(ActionNode, a).kind for a in actions)
        link = next(a for a in actions if cast(ActionNode, a).kind == "link")
        ctx.set_ext(link.id, {"hot": True})
        seen["ext"] = ctx.ext(link.id, "acme.reader")
        seen["node"] = ctx.node(link.id)
        seen["missing"] = ctx.node(link_id("z::@1"))
        seen["belongs"] = [e.target for e in ctx.edges("belongs_to", source=link.id)]
        seen["command"] = ctx.command("build:2").role
        seen["top"] = ctx.top
        seen["run"] = ([c.id for c in ctx.run.commands], [t.name for t in ctx.run.targets.nodes])
        with pytest.raises(KeyError):
            ctx.command("build:99")
        with pytest.raises(KeyError):
            ctx.ext(link_id("b::@1"), "acme.reader")

    reader = Probe(
        "acme.reader",
        body,
        reads=("action", "belongs_to", "ext:acme.reader"),
        writes=("ext:acme.reader",),
    )
    result = _analyze(reader, run=_compiled(), top=7)
    assert _status(result, "acme.reader").status == "ok", _status(result, "acme.reader")
    assert seen["kinds"] == ["compile", "link"]
    assert seen["ext"] == {"hot": True}
    assert seen["node"] is not None and seen["missing"] is None
    assert seen["belongs"] == ["target:a::@1"]
    assert (seen["command"], seen["top"]) == ("link", 7)
    assert seen["run"] == (["build:1", "build:2"], ["a"])


def test_setting_a_section_twice_is_refused() -> None:
    """One plugin, one section; the second call fails the plugin and drops the first."""

    def twice(ctx: AnalyzeContext) -> None:
        ctx.set_section({"a": 1}, version=1)
        ctx.set_section({"a": 2}, version=1)

    result = _analyze(Probe("acme.a", twice, writes=("section:acme.a",)))
    status = _status(result, "acme.a")
    assert status.status == "failed"
    assert "twice" in (status.message or "")
    assert _sections(result.report) == {}


@pytest.mark.parametrize("bad", [{"x": {1}}, object(), float("nan")])
def test_data_that_is_not_json_fails_the_plugin(bad: object) -> None:
    """The failure is where the plugin made the data, and no section is kept."""

    def set_bad(ctx: AnalyzeContext) -> None:
        ctx.set_section(bad, version=1)

    result = _analyze(Probe("acme.a", set_bad, writes=("section:acme.a",)))
    status = _status(result, "acme.a")
    assert status.status == "failed"
    assert "not JSON" in (status.message or "")
    assert _sections(result.report) == {}


def test_a_version_below_one_fails_the_plugin() -> None:
    """Section versions count from 1."""

    def zero(ctx: AnalyzeContext) -> None:
        ctx.set_section({}, version=0)

    probe = Probe("acme.a", zero, writes=("section:acme.a",))
    assert _status(_analyze(probe), "acme.a").status == "failed"


def _thing(plugin_id: str) -> Callable[[AnalyzeContext], None]:
    """A body that adds one node of the plugin's own type ``<id>.n``."""

    def body(ctx: AnalyzeContext) -> None:
        ctx.add_node(PluginNode(id=f"{plugin_id}.n:1", type=f"{plugin_id}.n", attrs={}))

    return body


def _boom(ctx: AnalyzeContext) -> None:
    raise RuntimeError("boom")


def _never(ctx: AnalyzeContext) -> None:
    raise AssertionError("must not run")


def test_a_failed_plugins_section_is_dropped_and_its_reader_skipped() -> None:
    """A later plugin never reads half of what a failed one wrote."""

    def writes_then_fails(ctx: AnalyzeContext) -> None:
        ctx.set_section({"half": True}, version=1)
        raise RuntimeError("boom")

    reader = Probe("acme.b", _never, reads=("section:acme.a",), writes=("section:acme.b",))
    report = _analyze(Probe("acme.a", writes_then_fails, writes=("section:acme.a",)), reader).report
    assert _sections(report) == {}
    assert [(s.id, s.status, s.message) for s in plugin_statuses(report)] == [
        ("acme.a", "failed", "RuntimeError: boom"),
        ("acme.b", "skipped", 'needs "section:acme.a" from acme.a, which failed'),
    ]
    assert reader.calls == 0


def test_section_reads_what_an_earlier_plugin_wrote() -> None:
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


def test_a_reader_of_what_a_failed_plugin_wrote_to_the_graph_is_skipped_naming_the_type() -> None:
    """The skip names the type, the writer and that it failed."""
    broken = Probe("acme.graph", _boom, writes=("acme.graph.n",))
    dependent = Probe("acme.use", _never, reads=("acme.graph.n",), writes=("section:acme.use",))
    status = _status(_analyze(broken, dependent), "acme.use")
    assert (status.status, status.message) == (
        "skipped",
        'needs "acme.graph.n" from acme.graph, which failed',
    )
    assert dependent.calls == 0


def test_a_skip_goes_down_the_chain_and_names_the_root_failure() -> None:
    """A skipped plugin wrote nothing, so its readers are skipped too, naming the first failure."""
    root = Probe("acme.a", _boom, writes=("acme.a.n",))
    middle = Probe("acme.b", _thing("acme.b"), reads=("acme.a.n",), writes=("acme.b.n",))
    last = Probe("acme.c", _never, reads=("acme.b.n",), writes=("section:acme.c",))
    report = _analyze(root, middle, last).report
    assert [(s.id, s.status, s.message) for s in plugin_statuses(report)] == [
        ("acme.a", "failed", "RuntimeError: boom"),
        ("acme.b", "skipped", 'needs "acme.a.n" from acme.a, which failed'),
        (
            "acme.c",
            "skipped",
            'needs "acme.b.n" from acme.b, which was skipped because acme.a failed',
        ),
    ]
    assert middle.calls == 0 and last.calls == 0


def test_one_failed_writer_of_a_type_skips_its_readers_though_another_ended_ok() -> None:
    """Part of the type is missing, so a reader would see an incomplete graph."""
    reason = Reason(text="because", facts=("command:build:1",))

    def fine(ctx: AnalyzeContext) -> None:
        compile_ = ctx.nodes("action")[0].id
        ctx.add_edge(
            "reads",
            ctx.file(RootedPath(root="build", path="x.h")),
            compile_,
            origin="measured",
            reason=reason,
        )

    good = Probe("acme.good", fine, reads=("action",), writes=("file", "reads"))
    bad = Probe("acme.bad", _boom, writes=("reads",))
    reader = Probe("acme.reader", _never, reads=("reads",), writes=("section:acme.reader",))
    result = _analyze(good, bad, reader, run=_compiled())
    assert _status(result, "acme.good").status == "ok"
    assert _status(result, "acme.reader").message == 'needs "reads" from acme.bad, which failed'


def test_of_several_missing_types_the_first_in_reads_is_named() -> None:
    """The declaration order decides, not the names or how the writer ended."""
    first = Probe("acme.a", _boom, writes=("acme.a.n",))
    skipped = Probe("acme.b", _thing("acme.b"), reads=("acme.a.n",), writes=("acme.b.n",))
    failed = Probe("acme.c", _boom, writes=("acme.c.z",))
    reader = Probe("acme.d", _never, reads=("acme.c.z", "acme.b.n"), writes=("section:acme.d",))
    later = Probe("acme.e", _never, reads=("acme.b.n", "acme.c.z"), writes=("section:acme.e",))
    result = _analyze(first, skipped, failed, reader, later)
    assert _status(result, "acme.d").message == 'needs "acme.c.z" from acme.c, which failed'
    assert _status(result, "acme.e").message == (
        'needs "acme.b.n" from acme.b, which was skipped because acme.a failed'
    )


def _read_node(ctx: AnalyzeContext) -> None:
    ctx.node(_link(ctx))


def _read_nodes(ctx: AnalyzeContext) -> None:
    ctx.nodes("file")


def _read_edges(ctx: AnalyzeContext) -> None:
    ctx.edges("writes")


def _read_ext(ctx: AnalyzeContext) -> None:
    ctx.ext(_link(ctx), "acme.b")


def _read_section(ctx: AnalyzeContext) -> None:
    ctx.section("acme.b")


def _add_node(ctx: AnalyzeContext) -> None:
    ctx.add_node(PluginNode(id="acme.a.t:1", type="acme.a.t", attrs={}))


def _file(ctx: AnalyzeContext) -> None:
    ctx.file(LIB)


def _unknown_target(ctx: AnalyzeContext) -> None:
    ctx.target("nope::@9")


def _add_edge(ctx: AnalyzeContext) -> None:
    link = _link(ctx)
    ctx.add_edge("acme.a.e", link, link, origin="modeled", reason=_reason())


def _set_ext(ctx: AnalyzeContext) -> None:
    ctx.set_ext(_link(ctx), {"n": 1})


def _set_section(ctx: AnalyzeContext) -> None:
    ctx.set_section({}, version=1)


@pytest.mark.parametrize(
    ("call", "refused"),
    [
        (_read_node, 'reads "action", which is not in its reads'),
        (_read_nodes, 'reads "file", which is not in its reads'),
        (_read_edges, 'reads "writes", which is not in its reads'),
        (_read_ext, 'reads "ext:acme.b", which is not in its reads'),
        (_read_section, 'reads "section:acme.b", which is not in its reads'),
        (_add_node, 'writes "acme.a.t", which is not in its writes'),
        (_file, 'writes "file", which is not in its writes'),
        # The declaration is checked before the target is looked up.
        (_unknown_target, 'writes "target", which is not in its writes'),
        (_add_edge, 'writes "acme.a.e", which is not in its writes'),
        (_set_ext, 'writes "ext:acme.a", which is not in its writes'),
        (_set_section, 'writes "section:acme.a", which is not in its writes'),
    ],
)
def test_each_graph_and_section_call_refuses_a_type_the_plugin_did_not_declare(
    call: Callable[[AnalyzeContext], None], refused: str
) -> None:
    """The plugin declares only ``action`` in writes, so each call is outside its declarations."""
    result = _analyze(Probe("acme.a", call, writes=("action",)))
    status = _status(result, "acme.a")
    assert (status.status, status.message) == ("failed", f"PluginError: plugin acme.a {refused}")
    assert (result.graph.nodes, result.graph.edges, _sections(result.report)) == ((), (), {})


def test_node_of_a_missing_id_is_none_if_its_type_is_read_and_refused_if_not() -> None:
    """The id names the type, so a missing node is checked as an existing one is."""
    seen: list[object] = []
    reader = Probe("acme.a", lambda ctx: seen.append(ctx.node(link_id("z::@1"))), reads=("action",))
    assert _status(_analyze(reader), "acme.a").status == "ok"
    assert seen == [None]

    stranger = Probe("acme.a", lambda ctx: ctx.node(link_id("z::@1")))
    status = _status(_analyze(stranger), "acme.a")
    message = 'PluginError: plugin acme.a reads "action", which is not in its reads'
    assert (status.status, status.message) == ("failed", message)


def _reads_own_nodes(ctx: AnalyzeContext) -> None:
    ctx.add_node(PluginNode(id="acme.a.t:1", type="acme.a.t", attrs={}))
    ctx.nodes("acme.a.t")


def _reads_own_ext(ctx: AnalyzeContext) -> None:
    ctx.add_node(PluginNode(id="acme.a.t:1", type="acme.a.t", attrs={}))
    ctx.set_ext("acme.a.t:1", {"n": 1})
    ctx.ext("acme.a.t:1", "acme.a")


def _reads_own_section(ctx: AnalyzeContext) -> None:
    ctx.set_section({"n": 1}, version=1)
    ctx.section("acme.a")


@pytest.mark.parametrize(
    ("body", "type_"),
    [
        (_reads_own_nodes, "acme.a.t"),
        (_reads_own_ext, "ext:acme.a"),
        (_reads_own_section, "section:acme.a"),
    ],
)
def test_reading_what_the_plugin_writes_needs_it_in_reads_too(
    body: Callable[[AnalyzeContext], None], type_: str
) -> None:
    """Writing a type does not allow reading it."""
    writes = ("acme.a.t", "ext:acme.a", "section:acme.a")
    status = _status(_analyze(Probe("acme.a", body, writes=writes)), "acme.a")
    assert (status.status, status.message) == (
        "failed",
        f'PluginError: plugin acme.a reads "{type_}", which is not in its reads',
    )


def test_a_plugin_that_catches_the_refusal_still_fails_and_loses_what_it_wrote() -> None:
    """The refusal is recorded; after the hook, the plugin fails and is rolled back.

    It rolls back what it wrote before the refusal and after it, its ``ext``
    on a node of another plugin included. The other plugin keeps its own.
    """

    def good(ctx: AnalyzeContext) -> None:
        ctx.set_ext(_link(ctx), {"keep": 1})

    def sly(ctx: AnalyzeContext) -> None:
        link = link_id("a::@1")
        ctx.add_node(PluginNode(id="acme.sly.t:1", type="acme.sly.t", attrs={}))
        with contextlib.suppress(PluginError):
            ctx.nodes("file")
        ctx.add_edge(
            "writes", link, ctx.file(LIB), origin="measured", reason=_reason("command:build:1")
        )
        ctx.set_ext(link, {"lost": 1})
        ctx.set_section({"lost": 1}, version=1)

    result = _analyze(
        Probe("acme.a", good, writes=("action", "ext:acme.a")),
        Probe(
            "acme.sly",
            sly,
            reads=("action",),
            writes=("acme.sly.t", "file", "writes", "ext:acme.sly", "section:acme.sly"),
        ),
    )
    status = _status(result, "acme.sly")
    assert (status.status, status.message) == (
        "failed",
        'PluginError: plugin acme.sly reads "file", which is not in its reads',
    )
    assert _status(result, "acme.a").status == "ok"
    assert [e.node.id for e in result.graph.nodes] == [link_id("a::@1")]
    assert result.graph.edges == ()
    assert result.graph.nodes[0].ext == {"acme.a": {"keep": 1}}
    assert _sections(result.report) == {}


def _writes_nothing(ctx: AnalyzeContext) -> None:
    pass


def test_a_plugin_that_declares_its_section_and_writes_none_fails() -> None:
    """Its readers would find nothing, so it fails, and they are skipped."""
    lazy = Probe("acme.a", _writes_nothing, writes=("section:acme.a",))
    reader = Probe("acme.b", _never, reads=("section:acme.a",), writes=("section:acme.b",))
    report = _analyze(lazy, reader).report
    assert [(s.id, s.status, s.message) for s in plugin_statuses(report)] == [
        (
            "acme.a",
            "failed",
            "PluginError: plugin acme.a declares section:acme.a in writes but wrote no section",
        ),
        ("acme.b", "skipped", 'needs "section:acme.a" from acme.a, which failed'),
    ]


def _set_ext_on_file(ctx: AnalyzeContext) -> None:
    ctx.set_ext(file_node_id(SRC), {"n": 1})


def _ext_of_file(ctx: AnalyzeContext) -> None:
    ctx.ext(file_node_id(SRC), ctx.plugin_id)


def _edge_from_file(ctx: AnalyzeContext) -> None:
    ctx.add_edge("reads", file_node_id(SRC), file_node_id(SRC), origin="measured", reason=_reason())


def _ext_of_edge(ctx: AnalyzeContext) -> None:
    edge = Edge(type="writes", source="x", target="y", origin="measured", reason=_reason())
    ctx.ext(edge, ctx.plugin_id)


@pytest.mark.parametrize(
    ("call", "refused"),
    [
        (_set_ext_on_file, 'node "file:source:a.c" of type file; declare "file"'),
        (_ext_of_file, 'node "file:source:a.c" of type file; declare "file"'),
        (_edge_from_file, 'node "file:source:a.c" of type file; declare "file"'),
        (_ext_of_edge, 'an edge of type writes; declare "writes"'),
    ],
)
def test_a_node_or_edge_of_an_undeclared_type_is_refused_whether_it_exists_or_not(
    call: Callable[[AnalyzeContext], None], refused: str
) -> None:
    """``acme.m`` makes the file between ``acme.a`` and ``acme.z``; both get the same refusal.

    The type comes from the id, so the outcome does not depend on the order.
    """

    def make(ctx: AnalyzeContext) -> None:
        ctx.file(SRC)

    probes = [
        Probe(id_, call, reads=(f"ext:{id_}",), writes=(f"ext:{id_}", "reads"))
        for id_ in ("acme.a", "acme.z")
    ]
    result = _analyze(probes[0], Probe("acme.m", make, writes=("file",)), probes[1])
    assert [(s.id, s.status, s.message) for s in plugin_statuses(result.report)] == [
        ("acme.a", "failed", f"PluginError: plugin acme.a uses {refused} in its reads or writes"),
        ("acme.m", "ok", None),
        ("acme.z", "failed", f"PluginError: plugin acme.z uses {refused} in its reads or writes"),
    ]


@pytest.mark.parametrize("fails", [False, True])
def test_a_reader_that_changes_what_it_read_changes_nothing_stored(fails: bool) -> None:
    """Reads return copies of attrs, ext and section, so no check or rollback is passed by.

    The writer gets no handle on its node either: the graph keeps a copy of
    the attrs it was given.
    """

    def write(ctx: AnalyzeContext) -> None:
        attrs: dict[str, object] = {"n": [1]}
        ctx.add_node(PluginNode(id="acme.a.t:1", type="acme.a.t", attrs=attrs))
        attrs["late"] = True
        ctx.set_ext("acme.a.t:1", {"k": [1]})
        ctx.set_section({"rows": [1]}, version=1)

    def tamper(ctx: AnalyzeContext) -> None:
        node = cast(PluginNode, ctx.node("acme.a.t:1"))
        cast("list[int]", node.attrs["n"]).append(2)
        cast(PluginNode, ctx.nodes("acme.a.t")[0]).attrs["evil"] = True
        ext = cast("dict[str, list[int]]", ctx.ext("acme.a.t:1", "acme.a"))
        ext["k"].append(2)
        section = cast("Section", ctx.section("acme.a"))
        cast("dict[str, list[object]]", section.data)["rows"].append("evil")
        if fails:
            raise RuntimeError("fails after the changes")

    writer = Probe("acme.a", write, writes=("acme.a.t", "ext:acme.a", "section:acme.a"))
    reader = Probe("acme.b", tamper, reads=("acme.a.t", "ext:acme.a", "section:acme.a"))
    result = _analyze(writer, reader)
    assert _status(result, "acme.b").status == ("failed" if fails else "ok")
    [entry] = result.graph.nodes
    assert entry.node == PluginNode(id="acme.a.t:1", type="acme.a.t", attrs={"n": [1]})
    assert entry.ext == {"acme.a": {"k": [1]}}
    assert result.report.sections["acme.a"].data == {"rows": [1]}
