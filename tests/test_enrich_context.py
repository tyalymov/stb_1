"""What an enrich plugin may add to the graph, and what is removed when it fails."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import pytest

from longpole.enrich import enrich_run
from longpole.enriched import (
    ActionNode,
    Enriched,
    FileNode,
    PluginNode,
    Reason,
    compile_id,
    file_node_id,
    link_id,
)
from longpole.errors import PluginError
from longpole.model import PluginStatus
from longpole.paths import RootedPath
from longpole.plugins.api import EnrichContext
from longpole.run import (
    Attachment,
    Command,
    Output,
    Run,
    RunHeader,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
)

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
    """Two commands writing ``liba.a``, the later-ending one with the size that counts."""
    target = Target(
        id="a::@1",
        name="a",
        type="STATIC_LIBRARY",
        imported=False,
        labels=(),
        defined_at=(),
        artifacts=(LIB,),
        sources=(Source(path=GEN, generated=True, language="C"),),
    )
    return Run(
        run=RunHeader(
            id="r1",
            labels=(),
            tool_version="0",
            build_dir="/b",
            source_dir="/s",
            source_root="/s",
        ),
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
        attachments=(
            Attachment(id="p/0", kind="k", plugin="p", path="raw/x.json", command=None),
            Attachment(id="p/1", kind="other", plugin="p", path="raw/y.json", command=None),
        ),
        ext={},
        plugins=(PluginStatus(id="core.cmake", version="1", status="ok", elapsed_ms=1),),
        warnings=(),
    )


@dataclass
class Probe:
    """A plugin whose hook is a function of the test."""

    id: str
    body: Callable[[EnrichContext], object]
    requires: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Run the test's body."""
        result = self.body(ctx)
        return cast("tuple[str, ...]", result) if result is not None else ()


@dataclass
class Passive:
    """A plugin with no enrich hook, there only to be required, as ``core.cmake`` is."""

    id: str
    requires: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1


def _nothing(ctx: EnrichContext) -> None:
    """A hook that adds nothing."""
    assert ctx.plugin_id


def _enrich(
    *plugins: Probe | Passive, run: Run | None = None, store: Path = Path("/nowhere")
) -> Enriched:
    return enrich_run(run or _run(), plugins, store_root=store)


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


def _status(result: Enriched, plugin_id: str) -> PluginStatus:
    return next(s for s in result.plugins if s.id == plugin_id)


def test_the_run_is_carried_and_the_stages_are_told_apart() -> None:
    """Assemble's plugins stay under ``assemble``; ``plugins`` is this stage's."""
    result = _enrich(Probe("acme.a", _nothing))
    assert result.commands == _run().commands
    assert [s.id for s in result.assemble.plugins] == ["core.cmake"]
    assert [s.id for s in result.plugins] == ["acme.a"]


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

    result = _enrich(Probe("acme.a", first), Probe("acme.b", second, requires=("acme.a",)))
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

    def body(ctx: EnrichContext) -> None:
        ctx.target("nope::@9")

    result = _enrich(Probe("acme.a", body))
    assert _status(result, "acme.a").status == "failed"
    assert "unknown target" in (_status(result, "acme.a").message or "")


def test_an_edge_records_origin_reason_author_and_a_plugin_can_add_its_own_type() -> None:
    """Facts of every kind resolve; the edge keeps its reason as given."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        out = ctx.file(LIB)
        ctx.add_edge("writes", link, out, origin="measured", reason=_reason("command:build:1"))
        ctx.add_edge(
            "acme.a.cites",
            link,
            ctx.target("a::@1"),
            origin="modeled",
            reason=_reason("target:a::@1", "target_edge:0", "attachment:p/0"),
        )

    result = _enrich(Probe("acme.a", body))
    assert _status(result, "acme.a").status == "ok"
    kinds = {e.edge.type: e for e in result.graph.edges}
    assert kinds["writes"].edge.origin == "measured"
    assert kinds["writes"].by == "acme.a"
    assert kinds["acme.a.cites"].edge.reason.facts[1] == "target_edge:0"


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
        assert ctx.ext(link) == {"acme.a": {"n": 1}, "acme.b": {"n": 2}}
        ctx.set_ext(link, {"n": 3})

    result = _enrich(Probe("acme.a", first), Probe("acme.b", second, requires=("acme.a",)))
    node = next(e for e in result.graph.nodes if e.node.id == link_id("a::@1"))
    assert node.ext == {"acme.a": {"n": 1}, "acme.b": {"n": 3}}
    assert result.graph.edges[0].ext == {"acme.a": {"m": 1}, "acme.b": {"m": 2}}


def test_ext_that_json_cannot_hold_and_unknown_elements_are_refused() -> None:
    """The failure belongs to the plugin that wrote it."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        with pytest.raises(ValueError, match="not JSON"):
            ctx.set_ext(link, {"x": object()})
        with pytest.raises(KeyError):
            ctx.set_ext("action:missing", {})

    assert _status(_enrich(Probe("acme.a", body)), "acme.a").status == "ok"


def _unprefixed(ctx: EnrichContext) -> None:
    ctx.add_node(PluginNode(id="thing:1", type="thing", attrs={}))


def _foreign(ctx: EnrichContext) -> None:
    ctx.add_node(PluginNode(id="acme.b.t:1", type="acme.b.t", attrs={}))


def _bad_id(ctx: EnrichContext) -> None:
    ctx.add_node(PluginNode(id="x:1", type="acme.a.t", attrs={}))


def _twice(ctx: EnrichContext) -> None:
    _link(ctx)
    _link(ctx)


@pytest.mark.parametrize("add", [_unprefixed, _foreign, _bad_id, _twice])
def test_nodes_with_the_wrong_type_or_id_are_refused(add: Callable[[EnrichContext], None]) -> None:
    """Plugin types are the plugin's own, ids start with the type, ids are unique."""

    def body(ctx: EnrichContext) -> None:
        with pytest.raises(PluginError):
            add(ctx)

    assert _status(_enrich(Probe("acme.a", body)), "acme.a").status == "ok"


def test_a_prefixed_node_type_is_accepted() -> None:
    """``<plugin id>.<name>`` with an id that starts ``<type>:``."""

    def body(ctx: EnrichContext) -> None:
        ctx.add_node(PluginNode(id="acme.a.thing:1", type="acme.a.thing", attrs={"k": 1}))

    result = _enrich(Probe("acme.a", body))
    assert result.graph.nodes[0].node.id == "acme.a.thing:1"


def test_an_action_must_say_its_kind_and_name_real_commands() -> None:
    """The id starts with the kind; commands are ids of the run."""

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
        with pytest.raises(PluginError, match="its kind"):
            ctx.add_node(replace(good, id="x:1"))
        with pytest.raises(PluginError, match="unknown commands"):
            ctx.add_node(replace(good, commands=("build:99",)))
        ctx.add_node(good)
        assert compile_id("a::@1", SRC).startswith("compile:")

    assert _status(_enrich(Probe("acme.a", body)), "acme.a").status == "ok"


def test_edges_that_break_the_rules_are_refused() -> None:
    """Missing end, foreign type, bad origin, no facts, unresolved fact, duplicate."""

    def body(ctx: EnrichContext) -> None:
        link = _link(ctx)
        out = ctx.file(LIB)
        good = _reason("command:build:1")
        with pytest.raises(PluginError, match="unknown node"):
            ctx.add_edge("writes", link, "file:nope", origin="measured", reason=good)
        with pytest.raises(PluginError, match="its own types"):
            ctx.add_edge("jumps_to", link, out, origin="measured", reason=good)
        with pytest.raises(PluginError, match="its own types"):
            ctx.add_edge("acme.b.x", link, out, origin="measured", reason=good)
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

    assert _status(_enrich(Probe("acme.a", body)), "acme.a").status == "ok"


def test_queries_see_what_earlier_plugins_added() -> None:
    """``node``, ``nodes`` and ``edges`` filter by type, source and target."""
    seen: dict[str, int] = {}

    def first(ctx: EnrichContext) -> None:
        link = _link(ctx)
        ctx.add_edge(
            "writes", link, ctx.file(LIB), origin="measured", reason=_reason("command:build:1")
        )

    def second(ctx: EnrichContext) -> None:
        seen["actions"] = len(ctx.nodes("action"))
        seen["files"] = len(ctx.nodes("file"))
        seen["all"] = len(ctx.nodes())
        seen["writes"] = len(ctx.edges("writes", source=link_id("a::@1")))
        seen["none"] = len(ctx.edges("reads"))
        seen["into"] = len(ctx.edges(target=ctx.file(LIB)))
        seen["unknown"] = len(ctx.edges(source="nope")) + len(ctx.edges(target="nope"))
        assert ctx.node("nope") is None
        assert ctx.node(link_id("a::@1")) is not None

    _enrich(Probe("acme.a", first), Probe("acme.b", second, requires=("acme.a",)))
    assert seen == {
        "actions": 1,
        "files": 1,
        "all": 2,
        "writes": 1,
        "none": 0,
        "into": 1,
        "unknown": 0,
    }


def test_a_failing_plugin_leaves_no_nodes_edges_or_ext_but_others_stay() -> None:
    """Its additions go, including its ext on nodes made by others, and the stage goes on."""

    def good(ctx: EnrichContext) -> None:
        _link(ctx)
        ctx.set_ext(link_id("a::@1"), {"keep": 1})

    def bad(ctx: EnrichContext) -> None:
        link = link_id("a::@1")
        out = ctx.file(LIB)
        ctx.add_node(PluginNode(id="acme.bad.t:1", type="acme.bad.t", attrs={}))
        ctx.add_edge("writes", link, out, origin="measured", reason=_reason("command:build:1"))
        ctx.set_ext(link, {"lost": 1})
        raise RuntimeError("boom")

    result = _enrich(Probe("acme.a", good), Probe("acme.bad", bad, requires=("acme.a",)))
    assert _status(result, "acme.bad").status == "failed"
    assert _status(result, "acme.a").status == "ok"
    assert [e.node.id for e in result.graph.nodes] == [link_id("a::@1")]
    assert result.graph.edges == ()
    assert result.graph.nodes[0].ext == {"acme.a": {"keep": 1}}


def test_a_hook_that_returns_the_wrong_thing_is_a_failure_and_is_discarded() -> None:
    """The engine finds it only after the hook ran; the graph is cleaned all the same."""

    def body(ctx: EnrichContext) -> object:
        _link(ctx)
        return "not a tuple"

    result = _enrich(Probe("acme.a", body))
    assert _status(result, "acme.a").status == "failed"
    assert result.graph.nodes == ()


def test_a_plugin_whose_requirement_failed_in_assemble_is_skipped() -> None:
    """The statuses of the run's plugins count as an earlier stage."""
    failed = PluginStatus(id="core.cmake", version="1", status="failed", elapsed_ms=1, message="x")
    run = replace(_run(), plugins=(failed,))
    result = _enrich(
        Passive("core.cmake"),
        Probe("acme.a", _nothing, requires=("core.cmake",)),
        Probe("acme.b", _nothing),
        run=run,
    )
    skipped = _status(result, "acme.a")
    assert skipped.status == "skipped"
    assert skipped.message == "needs core.cmake, which failed in an earlier stage"
    assert _status(result, "acme.b").status == "ok"


def test_a_requirement_absent_from_assemble_blocks_even_when_selected() -> None:
    """A plugin without the enrich hook wrote nothing here; only run.json's record counts."""
    result = _enrich(
        Passive("core.cmake"),
        Probe("acme.a", _nothing, requires=("core.cmake",)),
        run=replace(_run(), plugins=()),
    )
    status = _status(result, "acme.a")
    assert (status.status, status.message) == (
        "skipped",
        "needs core.cmake, which has no record in an earlier stage",
    )


def test_a_run_without_targets_but_with_commands_says_so() -> None:
    """The graph can be built, but the report should know there is no target graph."""
    result = _enrich(run=replace(_run(), targets=TargetGraph()))
    assert result.warnings == ("run has no target graph",)


def test_attachments_are_listed_and_resolved_against_the_store(tmp_path: Path) -> None:
    """A pruned capture is a FileNotFoundError; an unknown id a KeyError."""
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "x.json").write_text("{}")

    def body(ctx: EnrichContext) -> None:
        assert [a.id for a in ctx.attachments()] == ["p/0", "p/1"]
        assert [a.id for a in ctx.attachments("other")] == ["p/1"]
        assert ctx.attachment_path("p/0") == tmp_path / "raw" / "x.json"
        with pytest.raises(FileNotFoundError):
            ctx.attachment_path("p/1")
        with pytest.raises(KeyError):
            ctx.attachment_path("p/9")

    assert _status(_enrich(Probe("acme.a", body), store=tmp_path), "acme.a").status == "ok"
