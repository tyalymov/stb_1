"""What a plugin may read and write through its context, and that a failed plugin leaves nothing."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import cast

import pytest

from longpole.errors import PluginError
from longpole.graphtypes import (
    ActionNode,
    ActionPhase,
    FileNode,
    Reason,
    ResourceNode,
    compile_id,
    file_node_id,
    link_id,
    resource_id,
)
from longpole.model import PluginStatus
from longpole.paths import PathRoots, RootedPath
from longpole.plugins.api import EnrichContext, EnrichHook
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
from tests.support.runs import HEADER, Analysed, analysed, command, run_of, target
from tests.support.text import normalize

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
    """A compile and a link of one target, for the core to make actions of."""
    return run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        targets=[target("a::@1", "a")],
    )


def _analyze(*plugins: EnrichHook, run: Run | None = None) -> Analysed:
    return analysed(run or _run(), *plugins)


def _reason(*facts: str) -> Reason:
    return Reason(text="because", facts=facts or ("command:build:0",))


def _link(ctx: EnrichContext) -> str:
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


def _status(result: Analysed, plugin_id: str) -> PluginStatus:
    return next(s for s in result.report.plugins if s.id == plugin_id)


def test_a_plugin_reads_the_run_it_is_given_with_roots_that_never_resolve() -> None:
    """The run is the one given, except that its roots never ask the file system.

    The report has a status for each plugin given, and no other.
    """
    seen: list[Run] = []

    def body(ctx: EnrichContext) -> None:
        seen.append(ctx.run)

    result = _analyze(Probe("acme.a", body))
    given = _run()
    assert seen == [replace(given, roots=replace(given.roots, resolve=False))]
    assert [s.id for s in result.report.plugins] == ["acme.a"]


def test_file_and_target_nodes_are_derived_from_the_run_and_the_same_for_everyone() -> None:
    """Size is the last writer's; a written file and a generated source count as generated."""
    seen: dict[str, object] = {}

    def first(ctx: EnrichContext) -> None:
        seen["lib"] = ctx.file(LIB)
        seen["again"] = ctx.file(LIB)
        seen["target"] = ctx.target("a::@1")
        seen["src"] = ctx.file(SRC)
        seen["gen"] = ctx.file(GEN)

    def second(ctx: EnrichContext) -> None:
        seen["other"] = ctx.file(LIB)

    result = _analyze(
        Probe("acme.a", first),
        Probe("acme.b", second),
    )
    entries = {e.node.id: e for e in result.graph.nodes}
    files = {i: e.node for i, e in entries.items() if isinstance(e.node, FileNode)}
    assert seen["lib"] == seen["again"] == seen["other"] == file_node_id(LIB)
    assert entries[file_node_id(LIB)].by == "acme.a"
    assert (files[file_node_id(LIB)].size, files[file_node_id(LIB)].generated) == (120, True)
    assert (files[file_node_id(SRC)].size, files[file_node_id(SRC)].generated) == (None, False)
    assert files[file_node_id(GEN)].generated is True
    assert entries["target:a::@1"].by == "acme.a"


def test_an_unknown_target_is_refused() -> None:
    """The File API id must be one of the run's."""

    def body(ctx: EnrichContext) -> None:
        ctx.target("nope::@9")

    result = _analyze(Probe("acme.a", body))
    status = _status(result, "acme.a")
    assert status.status == "failed"
    assert "unknown target 'nope::@9'" in normalize(status.message or "")


def test_an_edge_records_origin_reason_and_author() -> None:
    """Facts of every kind resolve; the edge keeps its reason as given."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        out = ctx.file(LIB)
        ctx.add_edge("writes", link, out, origin="measured", reason=_reason("command:build:1"))
        ctx.add_edge(
            "belongs_to",
            link,
            ctx.target("a::@1"),
            origin="modeled",
            reason=_reason("target:a::@1", "target_edge:0"),
        )

    result = _analyze(Probe("acme.a", body))
    assert _status(result, "acme.a").status == "ok"
    kinds = {e.edge.type: e for e in result.graph.edges}
    assert kinds["writes"].edge.origin == "measured"
    assert kinds["writes"].by == "acme.a"
    assert kinds["belongs_to"].edge.reason.facts[1] == "target_edge:0"


def test_set_ext_touches_only_the_plugins_own_key() -> None:
    """Two plugins write on one node and one edge; each entry stays its own."""

    def first(ctx: EnrichContext) -> None:
        link = _link(ctx)
        edge = ctx.add_edge(
            "writes", link, ctx.file(LIB), origin="measured", reason=_reason("command:build:1")
        )
        ctx.set_ext(link, {"n": 1})
        ctx.set_ext(edge, {"m": 1})

    def second(ctx: EnrichContext) -> None:
        link = link_id("a::@1")
        edge = ctx.edges("writes")[0]
        ctx.set_ext(link, {"n": 2})
        ctx.set_ext(edge, {"m": 2})
        assert (ctx.ext(link, "acme.a"), ctx.ext(link, "acme.b")) == ({"n": 1}, {"n": 2})
        ctx.set_ext(link, {"n": 3})

    result = _analyze(
        Probe("acme.a", first),
        Probe(
            "acme.b",
            second,
        ),
    )
    node = next(e for e in result.graph.nodes if e.node.id == link_id("a::@1"))
    assert node.ext == {"acme.a": {"n": 1}, "acme.b": {"n": 3}}
    assert result.graph.edges[0].ext == {"acme.a": {"m": 1}, "acme.b": {"m": 2}}


def test_ext_that_json_cannot_hold_and_unknown_elements_are_refused() -> None:
    """The failure belongs to the plugin that wrote it."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        with pytest.raises(PluginError, match="not JSON"):
            ctx.set_ext(link, {"x": object()})
        with pytest.raises(PluginError, match="'action:missing', which does not exist"):
            ctx.set_ext("action:missing", {})

    probe = Probe("acme.a", body)
    assert _status(_analyze(probe), "acme.a").status == "ok"


def _file(ctx: EnrichContext) -> None:
    ctx.add_node(FileNode(id=file_node_id(OBJ), path=OBJ, size=None, generated=False))  # type: ignore[arg-type]


def _bad_id(ctx: EnrichContext) -> None:
    ctx.add_node(ResourceNode(id=5))  # type: ignore[arg-type]


def _twice(ctx: EnrichContext) -> None:
    _link(ctx)
    _link(ctx)


@pytest.mark.parametrize("add", [_file, _bad_id, _twice])
def test_nodes_with_the_wrong_type_or_id_are_refused(add: Callable[[EnrichContext], None]) -> None:
    """A plugin adds actions and resources only, with ids that are text and unique."""

    def body(ctx: EnrichContext) -> None:
        with pytest.raises(PluginError):
            add(ctx)

    probe = Probe("acme.a", body)
    assert _status(_analyze(probe), "acme.a").status == "ok"


def test_a_type_outside_the_model_is_refused_to_read_and_to_write() -> None:
    """A plugin has no node or edge types of its own, prefixed with its id or not."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        with pytest.raises(PluginError, match=r"unknown type 'acme\.a\.thing'"):
            ctx.nodes("acme.a.thing")
        with pytest.raises(PluginError, match="unknown type 'depends'"):
            ctx.edges("depends")
        with pytest.raises(PluginError, match=r"edge of type 'acme\.a\.rel'"):
            ctx.add_edge(
                "acme.a.rel", link, link, origin="modeled", reason=_reason("command:build:1")
            )
        with pytest.raises(PluginError, match=r"node \['not', 'a', 'key'\], which does not exist"):
            ctx.set_ext(["not", "a", "key"], {})  # type: ignore[arg-type]

    assert _status(_analyze(Probe("acme.a", body)), "acme.a").status == "ok"


def test_an_action_must_say_its_kind_and_name_real_commands() -> None:
    """The id starts with the kind; it has commands, and they are ids of the run."""

    def body(ctx: EnrichContext) -> None:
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
        with pytest.raises(PluginError, match="starts with its kind"):
            ctx.add_node(replace(good, id="x:1"))
        with pytest.raises(PluginError, match=r"unknown commands \['build:99'\]"):
            ctx.add_node(replace(good, commands=("build:99",)))
        with pytest.raises(PluginError, match="with no commands"):
            ctx.add_node(replace(good, commands=()))
        ctx.add_node(good)
        assert compile_id("a::@1", SRC).startswith("compile:")

    assert _status(_analyze(Probe("acme.a", body)), "acme.a").status == "ok"


def test_edges_that_break_the_rules_are_refused() -> None:
    """Each rule of an edge holds for a plugin.

    The rules: no missing end, no wrong end types, a kind on a ``reads`` edge
    and on no other, no node type as edge type, a known origin, facts that
    resolve in the run, no duplicate. An edge goes between the node types
    of ``EDGE_ENDS``; a resource fits no end of a ``reads`` edge.
    """

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        out = ctx.file(LIB)
        good = _reason("command:build:1")
        pool = resource_id("pool")
        ctx.add_node(ResourceNode(id=pool))
        with pytest.raises(PluginError, match="unknown node 'file:nope'"):
            ctx.add_edge("writes", link, "file:nope", origin="measured", reason=good)
        for type_, source, target_ in (
            ("writes", out, link),
            ("reads", pool, link),
            ("belongs_to", link, out),
            ("defined_in", link, ctx.target("a::@1")),
        ):
            with pytest.raises(PluginError, match=f"a {type_} edge goes from"):
                ctx.add_edge(type_, source, target_, origin="measured", reason=good)
        with pytest.raises(PluginError, match="kind None"):
            ctx.add_edge("reads", out, link, origin="measured", reason=good)
        with pytest.raises(PluginError, match="kind 'guessed'"):
            ctx.add_edge("reads", out, link, origin="measured", reason=good, kind="guessed")  # type: ignore[arg-type]
        with pytest.raises(PluginError, match="only a reads edge has a kind"):
            ctx.add_edge("writes", link, out, origin="measured", reason=good, kind="explicit")
        with pytest.raises(PluginError, match="edge of type 'action'"):
            ctx.add_edge("action", link, out, origin="measured", reason=good)
        with pytest.raises(PluginError, match="origin 'guessed'"):
            ctx.add_edge("writes", link, out, origin="guessed", reason=good)  # type: ignore[arg-type]
        with pytest.raises(PluginError, match="no facts"):
            ctx.add_edge("writes", link, out, origin="measured", reason=Reason(text="t", facts=()))
        for fact in ("command:build:99", "target_edge:5", "test:t", "session:build", "nonsense"):
            with pytest.raises(PluginError, match=re.escape(f"fact {fact!r} is not in the run")):
                ctx.add_edge("writes", link, out, origin="measured", reason=_reason(fact))
        ctx.add_edge("writes", link, out, origin="measured", reason=good)
        with pytest.raises(PluginError, match="twice"):
            ctx.add_edge("writes", link, out, origin="matched", reason=good)

    probe = Probe("acme.a", body)
    assert _status(_analyze(probe), "acme.a").status == "ok"


def test_a_plugin_that_adds_an_action_with_no_commands_fails_and_the_analysis_goes_on() -> None:
    """The graph refuses it, so the schedule never meets an action without a span.

    Before the refusal, such an action crashed the schedule and with it the
    whole analyze. Now the core's sections and graph are those of a run
    without the plugin.
    """

    def body(ctx: EnrichContext) -> None:
        ctx.add_node(
            ActionNode(
                id="custom:#none",
                kind="custom",
                session="build",
                commands=(),
                source=None,
                language=None,
                outputs=(),
                test=None,
                config=None,
                passed=None,
            )
        )

    alone = _analyze(run=_compiled())
    result = _analyze(Probe("acme.a", body), run=_compiled())
    assert _status(result, "acme.a").status == "failed"
    assert "with no commands" in normalize(_status(result, "acme.a").message or "")
    assert result.report.sections == alone.report.sections
    assert result.graph == alone.graph


def test_queries_see_what_earlier_plugins_added() -> None:
    """``node``, ``nodes`` and ``edges`` take a type and filter by source and target."""
    seen: dict[str, int] = {}

    def first(ctx: EnrichContext) -> None:
        link = _link(ctx)
        ctx.add_edge(
            "writes", link, ctx.file(LIB), origin="measured", reason=_reason("command:build:1")
        )

    def second(ctx: EnrichContext) -> None:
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
        Probe("acme.a", first),
        Probe("acme.b", second),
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


def test_a_failing_plugin_leaves_nothing_and_the_others_stay() -> None:
    """Its nodes, edges, ext, notes and action attributes go, on elements of others too."""

    def good(ctx: EnrichContext) -> None:
        _link(ctx)
        ctx.set_ext(link_id("a::@1"), {"keep": 1})

    def bad(ctx: EnrichContext) -> None:
        link = link_id("a::@1")
        out = ctx.file(LIB)
        ctx.add_node(ResourceNode(id=resource_id("lost")))
        edge = ctx.add_edge(
            "writes", link, out, origin="measured", reason=_reason("command:build:1")
        )
        ctx.set_ext(link, {"lost": 1})
        ctx.set_ext(edge, {"lost": 1})
        ctx.set_note(link, "lost")
        ctx.set_note(edge, "lost")
        ctx.set_action(link, outcome="cache_hit", placement="remote")
        raise RuntimeError("boom")

    result = _analyze(
        Probe("acme.a", good),
        Probe(
            "acme.bad",
            bad,
        ),
    )
    assert _status(result, "acme.bad").status == "failed"
    assert _status(result, "acme.a").status == "ok"
    assert [e.node.id for e in result.graph.nodes] == [link_id("a::@1")]
    assert result.graph.edges == ()
    assert result.graph.nodes[0].ext == {"acme.a": {"keep": 1}}
    assert result.graph.nodes[0].node == replace(
        cast(ActionNode, result.graph.nodes[0].node), outcome="executed", placement="local"
    )
    assert result.graph.nodes[0].node.note is None


def test_a_node_a_failed_plugin_made_is_made_again_by_the_next_plugin_that_asks() -> None:
    """The failed plugin's file node is gone, so a later plugin makes it anew and is its author."""

    def fails(ctx: EnrichContext) -> None:
        ctx.file(LIB)
        raise RuntimeError("boom")

    def makes(ctx: EnrichContext) -> None:
        ctx.file(LIB)

    result = _analyze(
        Probe("acme.a", fails),
        Probe("acme.b", makes),
    )
    assert _status(result, "acme.a").status == "failed"
    assert [(e.node.id, e.by) for e in result.graph.nodes] == [("file:build:liba.a", "acme.b")]


def test_a_hook_that_returns_the_wrong_thing_is_a_failure_and_is_discarded() -> None:
    """The engine finds it only after the hook ran; its copy of the graph is dropped anyway."""

    def body(ctx: EnrichContext) -> object:
        _link(ctx)
        return "not a tuple"

    result = _analyze(Probe("acme.a", body))
    status = _status(result, "acme.a")
    assert status.status == "failed"
    assert "returned str, not a tuple" in normalize(status.message or "")
    assert result.graph.nodes == ()


def test_one_hook_adds_to_the_graph_and_reads_it_back_with_the_run() -> None:
    """Nodes, edges, ext and commands of the graph, its own additions included."""
    seen: dict[str, object] = {}

    def body(ctx: EnrichContext) -> None:
        actions = ctx.nodes("action")
        seen["kinds"] = sorted(cast(ActionNode, a).kind for a in actions)
        link = next(a for a in actions if cast(ActionNode, a).kind == "link")
        ctx.set_ext(link.id, {"hot": True})
        seen["ext"] = ctx.ext(link.id, "acme.reader")
        seen["node"] = ctx.node(link.id)
        seen["missing"] = ctx.node(link_id("z::@1"))
        seen["belongs"] = [e.target for e in ctx.edges("belongs_to", source=link.id)]
        seen["command"] = ctx.command("build:2").role
        seen["run"] = ([c.id for c in ctx.run.commands], [t.name for t in ctx.run.targets.nodes])
        with pytest.raises(KeyError):
            ctx.command("build:99")
        with pytest.raises(KeyError):
            ctx.ext(link_id("b::@1"), "acme.reader")

    reader = Probe(
        "acme.reader",
        body,
    )
    result = _analyze(reader, run=_compiled())
    assert _status(result, "acme.reader").status == "ok", _status(result, "acme.reader")
    assert seen["kinds"] == ["compile", "link"]
    assert seen["ext"] == {"hot": True}
    assert seen["node"] is not None and seen["missing"] is None
    assert seen["belongs"] == ["target:a::@1"]
    assert seen["command"] == "link"
    assert seen["run"] == (["build:1", "build:2"], ["a"])


def test_plugins_run_in_id_order_and_a_later_one_sees_every_write_of_an_earlier_one() -> None:
    """The order they are given in does not matter; ``acme.b`` reads what ``acme.a`` wrote."""
    seen: dict[str, object] = {}
    pool = resource_id("pool")

    def writes(ctx: EnrichContext) -> None:
        link = _link(ctx)
        ctx.add_node(ResourceNode(id=pool, capacity=2))
        edge = ctx.add_edge("uses", link, pool, origin="modeled", reason=_reason())
        ctx.set_ext(link, {"n": 3})
        ctx.set_note(edge, "one slot")
        ctx.set_action(link, phases=(ActionPhase(name="running", duration_ms=4),))

    def reads(ctx: EnrichContext) -> None:
        link = link_id("a::@1")
        seen["ext"] = ctx.ext(link, "acme.a")
        seen["phases"] = cast(ActionNode, ctx.node(link)).phases
        seen["uses"] = [(e.target, e.note) for e in ctx.edges("uses", source=link)]
        seen["pool"] = ctx.node(pool)

    report = _analyze(Probe("acme.b", reads), Probe("acme.a", writes)).report
    assert [s.id for s in report.plugins] == ["acme.a", "acme.b"]
    assert seen == {
        "ext": {"n": 3},
        "phases": (ActionPhase(name="running", duration_ms=4),),
        "uses": [(pool, "one slot")],
        "pool": ResourceNode(id=pool, capacity=2),
    }


def test_node_of_a_missing_id_is_none() -> None:
    """Asking for a node that is not there is not an error."""
    seen: list[object] = []
    reader = Probe("acme.a", lambda ctx: seen.append(ctx.node(link_id("z::@1"))))
    assert _status(_analyze(reader), "acme.a").status == "ok"
    assert seen == [None]


def test_a_plugin_may_not_add_a_wait() -> None:
    """The schedule derives the waits after the plugins; the refused call adds nothing."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        with pytest.raises(PluginError, match="the schedule derives"):
            ctx.add_edge("waited_for", link, link, origin="modeled", reason=_reason())

    result = _analyze(Probe("acme.a", body))
    assert _status(result, "acme.a").status == "ok"
    assert result.graph.edges == ()


def test_the_schedule_runs_after_the_plugins_and_uses_what_they_added() -> None:
    """A header read that only a plugin knows gives a wait; inside the hook there are no waits.

    The core alone sees the compile read ``main.c`` and the custom command
    write ``version.h``, so it has no file wait between them. The plugin adds
    the read of ``version.h``, and the schedule turns it into a wait. The
    link gives the core a wait of its own, so a schedule that ran before the
    plugins would show in the hook.
    """
    compile_ = compile_id("app::@1", RootedPath(root="source", path="main.c"))
    seen: list[int] = []

    def body(ctx: EnrichContext) -> None:
        seen.append(len(ctx.edges("waited_for")))
        header = ctx.file(RootedPath(root="build", path="version.h"))
        ctx.add_edge(
            "reads",
            header,
            compile_,
            origin="measured",
            reason=_reason("command:build:2"),
            kind="discovered",
        )

    run = run_of(
        command("build:1", "custom", outputs=("version.h",)),
        command("build:2", "compile", start=20, target="app", source="main.c", outputs=("main.o",)),
        command("build:3", "link", start=40, target="app", outputs=("app",)),
        targets=[target("app::@1", "app", type_="EXECUTABLE", artifacts=("app",))],
    )
    result = _analyze(Probe("acme.a", body), run=run)
    assert _status(result, "acme.a").status == "ok"
    assert seen == [0]
    waits = {
        (e.edge.source, e.edge.target): e.edge.reason.text
        for e in result.graph.edges
        if e.edge.type == "waited_for"
    }
    reads = [e.edge for e in result.graph.edges if e.by == "acme.a"]
    assert [(e.type, e.kind) for e in reads] == [("reads", "discovered")]
    reason = normalize(waits[(compile_, "custom:build:version.h")])
    assert "reads version.h, written by custom command version.h" in reason


@pytest.mark.parametrize("fails", [False, True])
def test_a_reader_that_changes_what_it_read_changes_nothing_stored(fails: bool) -> None:
    """Reads return copies of ext, so no check or rollback is passed by.

    The writer gets no handle on its ext either: the graph keeps a copy of the
    data it was given.
    """
    pool = resource_id("pool")

    def write(ctx: EnrichContext) -> None:
        ctx.add_node(ResourceNode(id=pool))
        data: dict[str, object] = {"k": [1]}
        ctx.set_ext(pool, data)
        data["late"] = True

    def tamper(ctx: EnrichContext) -> None:
        ext = cast("dict[str, list[int]]", ctx.ext(pool, "acme.a"))
        ext["k"].append(2)
        if fails:
            raise RuntimeError("fails after the changes")

    writer = Probe("acme.a", write)
    reader = Probe("acme.b", tamper)
    result = _analyze(writer, reader)
    assert _status(result, "acme.b").status == ("failed" if fails else "ok")
    [entry] = result.graph.nodes
    assert entry.node == ResourceNode(id=pool)
    assert entry.ext == {"acme.a": {"k": [1]}}


def test_a_plugin_sets_the_outcome_placement_and_phases_of_any_action() -> None:
    """Of a core action too; what it does not give stays as it was."""
    compile_ = compile_id("a::@1", SRC)
    phases = (
        ActionPhase(name="running", duration_ms=6),
        ActionPhase(name="queued", duration_ms=3),
    )

    def body(ctx: EnrichContext) -> None:
        ctx.set_action(compile_, outcome="cache_hit")
        ctx.set_action(compile_, placement="remote", phases=phases)

    result = _analyze(Probe("acme.a", body), run=_compiled())
    assert _status(result, "acme.a").status == "ok"
    node = next(e.node for e in result.graph.nodes if e.node.id == compile_)
    assert isinstance(node, ActionNode)
    assert (node.outcome, node.placement, node.phases) == ("cache_hit", "remote", phases)


def test_a_plugin_notes_any_node_or_edge() -> None:
    """A core node and a core edge; ``None`` clears a note."""
    compile_ = compile_id("a::@1", SRC)

    def body(ctx: EnrichContext) -> None:
        [edge] = ctx.edges("belongs_to", source=compile_)
        ctx.set_note(compile_, "slow")
        ctx.set_note(edge, "by its target")
        ctx.set_note(ctx.target("a::@1"), "gone")
        ctx.set_note(ctx.target("a::@1"), None)

    result = _analyze(Probe("acme.a", body), run=_compiled())
    notes = {e.node.id: e.node.note for e in result.graph.nodes if e.node.note is not None}
    edges = {(e.edge.type, e.edge.source): e.edge.note for e in result.graph.edges}
    assert notes == {compile_: "slow"}
    assert edges[("belongs_to", compile_)] == "by its target"


def test_a_plugin_adds_a_resource_and_an_action_that_uses_it() -> None:
    """The resource is the plugin's; the edge goes from an action to it."""
    compile_ = compile_id("a::@1", SRC)
    pool = resource_id("cache")

    def body(ctx: EnrichContext) -> None:
        ctx.add_node(ResourceNode(id=pool))
        ctx.add_edge("uses", compile_, pool, origin="measured", reason=_reason("command:build:1"))
        with pytest.raises(PluginError, match="a uses edge goes from"):
            ctx.add_edge(
                "uses", pool, compile_, origin="measured", reason=_reason("command:build:1")
            )

    result = _analyze(Probe("acme.a", body), run=_compiled())
    assert _status(result, "acme.a").status == "ok"
    [entry] = [e for e in result.graph.nodes if e.node.id == pool]
    assert (entry.node, entry.by) == (ResourceNode(id=pool), "acme.a")
    [uses] = [e for e in result.graph.edges if e.edge.type == "uses"]
    assert (uses.edge.source, uses.edge.target, uses.by) == (compile_, pool, "acme.a")


def _custom(**changes: object) -> ActionNode:
    """A custom action of the compiled run, with fields changed to values a type checker refuses."""
    action = ActionNode(
        id="custom:x",
        kind="custom",
        session="build",
        commands=("build:1",),
        source=None,
        language=None,
        outputs=(),
        test=None,
        config=None,
        passed=None,
    )
    return replace(action, **changes)  # type: ignore[arg-type]


def _read_src(ctx: EnrichContext, reason: object) -> object:
    """Add the core's read of the source again, with this reason; refused before the duplicate."""
    compile_ = compile_id("a::@1", SRC)
    return ctx.add_edge(
        "reads",
        ctx.file(SRC),
        compile_,
        origin="measured",
        reason=cast(Reason, reason),
        kind="explicit",
    )


def test_refused_calls_change_nothing() -> None:
    """A plugin that catches every refusal and ends ok leaves the graph as the core made it.

    Each call is refused with a PluginError, a call of the wrong type too, so a
    plugin's own mistake is a refusal like any other and not a crash.
    """
    compile_ = compile_id("a::@1", SRC)
    calls: list[Callable[[EnrichContext], object]] = [
        lambda ctx: ctx.add_node(_custom(id="banana:x", kind="banana")),
        lambda ctx: ctx.add_node(_custom(session="bogus")),
        lambda ctx: ctx.add_node(_custom(session=None)),
        lambda ctx: ctx.add_node(_custom(commands=["build:1"])),
        lambda ctx: ctx.add_node(_custom(commands=5)),
        lambda ctx: ctx.add_node(_custom(commands=(["build:1"],))),
        lambda ctx: ctx.add_node(_custom(outputs=["x.o"])),
        lambda ctx: ctx.add_node(_custom(outputs=("x.o",))),
        lambda ctx: ctx.add_node(_custom(source="a.c")),
        lambda ctx: ctx.add_node(_custom(source=RootedPath(root=5, path="a.c"))),  # type: ignore[arg-type]
        lambda ctx: ctx.add_node(_custom(outputs=(RootedPath(root="build", path=None),))),  # type: ignore[arg-type]
        lambda ctx: ctx.add_node(_custom(language=5)),
        lambda ctx: ctx.add_node(_custom(test=["t"])),
        lambda ctx: ctx.add_node(_custom(config=1)),
        lambda ctx: ctx.add_node(_custom(passed="yes")),
        lambda ctx: ctx.file("a.c"),  # type: ignore[arg-type]
        lambda ctx: ctx.file(RootedPath(root=5, path="a.c")),  # type: ignore[arg-type]
        lambda ctx: ctx.file(RootedPath(root="build", path=None)),  # type: ignore[arg-type]
        lambda ctx: ctx.target([]),  # type: ignore[arg-type]
        lambda ctx: ctx.nodes([]),  # type: ignore[arg-type]
        lambda ctx: ctx.edges(["reads"]),  # type: ignore[arg-type]
        lambda ctx: ctx.add_edge(
            ["reads"],  # type: ignore[arg-type]
            ctx.file(SRC),
            compile_,
            origin="measured",
            reason=_reason("command:build:1"),
        ),
        lambda ctx: _read_src(ctx, "why"),
        lambda ctx: _read_src(ctx, Reason(text="t", facts=(1,))),  # type: ignore[arg-type]
        lambda ctx: _read_src(ctx, Reason(text="t", facts=["command:build:1"])),  # type: ignore[arg-type]
        lambda ctx: ctx.set_note(slice(None), "x"),  # type: ignore[arg-type]
        lambda ctx: ctx.set_ext(compile_, [1]),  # type: ignore[arg-type]
        lambda ctx: ctx.set_ext(compile_, {"x": float("nan")}),
        lambda ctx: ctx.set_ext(compile_, {1: "x"}),  # type: ignore[dict-item]
        lambda ctx: ctx.set_action(compile_, outcome="lost"),  # type: ignore[arg-type]
        lambda ctx: ctx.set_action(
            compile_,
            placement="remote",
            phases=(ActionPhase(name="running", duration_ms=1),) * 2,
        ),
        lambda ctx: ctx.set_action("target:a::@1", outcome="cache_hit"),
        lambda ctx: ctx.set_note(compile_, 5),  # type: ignore[arg-type]
        lambda ctx: ctx.set_note("file:nope", "x"),
        lambda ctx: ctx.set_ext(compile_, {"x": object()}),
        lambda ctx: ctx.target("nope::@9"),
        lambda ctx: ctx.add_node(ResourceNode(id="resource:x", capacity=0)),
        lambda ctx: ctx.add_edge(
            "waited_for", compile_, compile_, origin="modeled", reason=_reason("command:build:1")
        ),
        lambda ctx: ctx.add_edge(
            "reads", ctx.file(SRC), compile_, origin="measured", reason=_reason(), kind="explicit"
        ),
    ]

    def body(ctx: EnrichContext) -> None:
        for call in calls:
            with pytest.raises(PluginError):
                call(ctx)

    alone = _analyze(run=_compiled())
    result = _analyze(Probe("acme.a", body), run=_compiled())
    assert _status(result, "acme.a").status == "ok"
    assert result.graph == alone.graph


def test_a_plugin_cannot_write_as_another() -> None:
    """Neither dataclasses.replace() nor setting plugin_id makes the context write as another."""

    def body(ctx: EnrichContext) -> None:
        with pytest.raises(TypeError):
            replace(ctx, plugin_id="core")  # type: ignore[type-var]
        with pytest.raises(AttributeError):
            ctx.plugin_id = "acme.b"  # type: ignore[misc]
        ctx.add_node(ResourceNode(id=resource_id("pool")))

    result = _analyze(Probe("acme.a", body), run=_compiled())
    assert _status(result, "acme.a").status == "ok"
    [entry] = [e for e in result.graph.nodes if e.node.type == "resource"]
    assert entry.by == "acme.a"
