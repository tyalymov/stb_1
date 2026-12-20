"""``enriched.json`` round-trips through its model and obeys its published schema."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from longpole.enriched import (
    ENRICHED_FILE,
    ENRICHED_FORMAT_VERSION,
    INSTALL_ID,
    ActionNode,
    Edge,
    EdgeEntry,
    Enriched,
    FileNode,
    Graph,
    NodeEntry,
    PluginNode,
    Reason,
    StageLog,
    TargetNode,
    action_span,
    compile_id,
    ctest_id,
    custom_id,
    file_node_id,
    link_id,
    read_enriched,
    target_node_id,
    unkeyed_custom_id,
    write_enriched,
)
from longpole.errors import EnrichedFormatError
from longpole.model import PluginStatus
from longpole.paths import RootedPath
from longpole.run import Command, Frame, RunHeader, TargetGraph
from tests.support.schemas import enriched_errors

LIB = RootedPath(root="build", path="libb.dylib")
GEN = RootedPath(root="build", path="gen_b.c")
LISTS = RootedPath(root="source", path="CMakeLists.txt")


def command(id_: str, start_ms: int, duration_ms: int) -> Command:
    """A bare command; only its times matter here."""
    return Command(
        id=id_,
        session="build",
        role="link",
        command_line=None,
        argv=None,
        working_dir=RootedPath(root="build", path="."),
        result=0,
        start_ms=start_ms,
        duration_ms=duration_ms,
        outputs=(),
        target=None,
        source=None,
        language=None,
        config=None,
        test_name=None,
        metrics=None,
        host_load=None,
        extra={},
    )


def header() -> RunHeader:
    """The identity of a run."""
    return RunHeader(
        id="20261217T101500.123Z-a1b2c3",
        labels=(),
        tool_version="0.1.0",
        build_dir="/w/b",
        source_dir="/w/s",
        source_root="/w/s",
    )


def empty() -> Enriched:
    """What enrich writes for a run without captures."""
    return Enriched(
        run=header(),
        sessions=(),
        targets=TargetGraph(),
        tests=(),
        commands=(),
        attachments=(),
        ext={},
        assemble=StageLog(warnings=("no captures",)),
        graph=Graph(),
        plugins=(),
        warnings=(),
    )


def full() -> Enriched:
    """A graph with one node of every kind, one edge of every origin, and ext on both."""
    link = ActionNode(
        id=link_id("b::@6890"),
        kind="link",
        session="build",
        commands=("build:7",),
        source=None,
        language="C",
        outputs=(LIB,),
        test=None,
        config=None,
        passed=None,
    )
    test = ActionNode(
        id=ctest_id("hello_runs"),
        kind="test",
        session="test",
        commands=("test:2",),
        source=None,
        language=None,
        outputs=(),
        test="hello_runs",
        config="Debug",
        passed=False,
    )
    at = (Frame(file=LISTS, line=49, command="target_link_libraries"),)
    enriched = replace(
        empty(),
        commands=(command("build:7", 1000, 40), command("test:2", 1100, 5)),
        ext={"acme.sccache": {"hits": 12}},
        assemble=StageLog(
            plugins=(PluginStatus(id="core.cmake", version="0.1.0", status="ok", elapsed_ms=41),),
            warnings=("3 build captures; took the newest",),
        ),
        graph=Graph(
            nodes=(
                NodeEntry(
                    node=TargetNode(id=target_node_id("b::@6890"), target="b::@6890"),
                    by="core.actions",
                ),
                NodeEntry(node=link, by="core.actions", ext={"acme.probe": {"n": 1}}),
                NodeEntry(node=test, by="core.actions"),
                NodeEntry(
                    node=FileNode(id=file_node_id(LIB), path=LIB, size=33480, generated=True),
                    by="core.files",
                ),
                NodeEntry(
                    node=FileNode(id=file_node_id(LISTS), path=LISTS, size=None, generated=False),
                    by="core.tests",
                ),
                NodeEntry(
                    node=PluginNode(
                        id="clang.header:source:inc/x.h", type="clang.header", attrs={"n": 2}
                    ),
                    by="clang",
                ),
            ),
            edges=(
                EdgeEntry(
                    edge=Edge(
                        type="waited_for",
                        source=link_id("c::@6890"),
                        target=link.id,
                        origin="modeled",
                        reason=Reason(
                            text="c links b (CMakeLists.txt:49 target_link_libraries)",
                            facts=("target_edge:1",),
                            at=at,
                        ),
                    ),
                    by="core.schedule",
                    ext={"acme.probe": {"slack_ms": 3}},
                ),
                EdgeEntry(
                    edge=Edge(
                        type="writes",
                        source=link.id,
                        target=file_node_id(LIB),
                        origin="measured",
                        reason=Reason(text="build:7 wrote it", facts=("command:build:7",)),
                    ),
                    by="core.files",
                ),
                EdgeEntry(
                    edge=Edge(
                        type="belongs_to",
                        source=test.id,
                        target=target_node_id("b::@6890"),
                        origin="matched",
                        reason=Reason(
                            text="its program is the artifact", facts=("test:hello_runs",)
                        ),
                    ),
                    by="core.tests",
                ),
            ),
        ),
        plugins=(
            PluginStatus(
                id="acme.broken",
                version="1",
                status="failed",
                elapsed_ms=1,
                message="boom",
                warnings=("w",),
            ),
        ),
        warnings=("run has no target graph",),
    )
    # The file lists the graph sorted, so the fixture is sorted to compare equal after a round trip.
    graph = enriched.graph
    return replace(
        enriched,
        graph=Graph(
            nodes=tuple(sorted(graph.nodes, key=lambda e: e.node.id)),
            edges=tuple(
                sorted(graph.edges, key=lambda e: (e.edge.type, e.edge.source, e.edge.target))
            ),
        ),
    )


def document(directory: Path) -> Any:
    """The written file as parsed JSON, the way a reader sees it."""
    return json.loads((directory / ENRICHED_FILE).read_text("utf-8"))


@pytest.mark.parametrize("make", [full, empty])
def test_an_enriched_run_reads_back_as_it_was_written(tmp_path: Path, make: Any) -> None:
    """Every field survives the file, the graph and the carried parts alike."""
    enriched = cast(Enriched, make())
    write_enriched(tmp_path, enriched)
    assert read_enriched(tmp_path) == enriched


@pytest.mark.parametrize("make", [full, empty])
def test_what_is_written_matches_the_schema(tmp_path: Path, make: Any) -> None:
    """The schema and the serialisation cannot drift apart."""
    write_enriched(tmp_path, cast(Enriched, make()))
    assert enriched_errors(document(tmp_path)) == []


def test_the_file_is_sorted_so_the_same_graph_gives_the_same_bytes(tmp_path: Path) -> None:
    """Nodes by id, edges by type, source and target, whatever order plugins added them in."""
    enriched = full()
    shuffled = replace(
        enriched,
        graph=Graph(
            nodes=tuple(reversed(enriched.graph.nodes)),
            edges=tuple(reversed(enriched.graph.edges)),
        ),
    )
    write_enriched(tmp_path, enriched)
    first = (tmp_path / ENRICHED_FILE).read_text("utf-8")
    write_enriched(tmp_path, shuffled)
    assert (tmp_path / ENRICHED_FILE).read_text("utf-8") == first
    nodes = [node["id"] for node in document(tmp_path)["graph"]["nodes"]]
    assert nodes == sorted(nodes)
    edges = [(e["type"], e["source"], e["target"]) for e in document(tmp_path)["graph"]["edges"]]
    assert edges == sorted(edges)


def test_the_schema_rejects_unknown_keys_and_another_format_version(tmp_path: Path) -> None:
    """Closed objects catch a misspelt field; the version is pinned to 1."""
    write_enriched(tmp_path, full())
    data = document(tmp_path)
    assert enriched_errors({**data, "surprise": 1})
    assert enriched_errors({**data, "format_version": ENRICHED_FORMAT_VERSION + 1})
    data["graph"]["nodes"][0]["colour"] = "red"
    assert enriched_errors(data)


def test_the_schema_holds_plugins_to_their_prefix_and_edges_to_their_reasons(
    tmp_path: Path,
) -> None:
    """A type without a dot is a core type; an edge without a fact has no reason."""
    write_enriched(tmp_path, full())
    data = document(tmp_path)
    data["graph"]["nodes"].append(
        {"id": "thing:1", "type": "thing", "attrs": {}, "by": "acme", "ext": {}}
    )
    assert enriched_errors(data)
    data = document(tmp_path)
    data["graph"]["edges"][0]["type"] = "jumps_to"
    assert enriched_errors(data)
    data = document(tmp_path)
    data["graph"]["edges"][0]["reason"]["facts"] = []
    assert enriched_errors(data)
    data = document(tmp_path)
    data["graph"]["edges"][0]["origin"] = "guessed"
    assert enriched_errors(data)


def test_the_schema_leaves_plugin_data_open(tmp_path: Path) -> None:
    """``ext`` and ``attrs`` hold whatever their owners put there."""
    write_enriched(tmp_path, full())
    data = document(tmp_path)
    data["ext"]["acme.other"] = {"anything": [1, "two"]}
    data["graph"]["nodes"][0]["ext"]["acme.other"] = None
    data["graph"]["edges"][0]["ext"]["acme.other"] = [1]
    plugin_node = next(n for n in data["graph"]["nodes"] if n["type"] == "clang.header")
    plugin_node["attrs"]["any"] = {"deep": None}
    assert enriched_errors(data) == []


def test_another_format_version_is_refused(tmp_path: Path) -> None:
    """A reader does not guess at a layout it does not know."""
    write_enriched(tmp_path, replace(empty(), format_version=ENRICHED_FORMAT_VERSION + 1))
    with pytest.raises(EnrichedFormatError, match=f"format version {ENRICHED_FORMAT_VERSION + 1}"):
        read_enriched(tmp_path)


def _bad_run_id(data: dict[str, Any]) -> None:
    data["run"]["id"] = 7


def _bad_action_kind(data: dict[str, Any]) -> None:
    action = next(n for n in data["graph"]["nodes"] if n["type"] == "action")
    action["kind"] = "x"


def _bad_origin(data: dict[str, Any]) -> None:
    data["graph"]["edges"][0]["origin"] = "guessed"


def _no_assemble(data: dict[str, Any]) -> None:
    del data["assemble"]


@pytest.mark.parametrize(
    ("damage", "named"),
    [
        (_bad_run_id, "'id'"),
        (_bad_action_kind, "'kind'"),
        (_bad_origin, "'origin'"),
        (_no_assemble, "'assemble'"),
    ],
)
def test_a_malformed_file_is_named_in_the_error(
    tmp_path: Path, damage: Callable[[dict[str, Any]], None], named: str
) -> None:
    """A wrong type, a made-up kind or origin, or a missing part names the file and the field."""
    write_enriched(tmp_path, full())
    data = document(tmp_path)
    damage(data)
    (tmp_path / ENRICHED_FILE).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(EnrichedFormatError, match=rf"enriched\.json.*{named}"):
        read_enriched(tmp_path)


def test_a_file_that_is_not_json_is_named_in_the_error(tmp_path: Path) -> None:
    """Broken JSON is a format error too."""
    (tmp_path / ENRICHED_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(EnrichedFormatError, match=r"enriched\.json.*not JSON"):
        read_enriched(tmp_path)


def test_a_directory_without_an_enriched_run_is_not_found(tmp_path: Path) -> None:
    """Missing is not malformed."""
    with pytest.raises(FileNotFoundError):
        read_enriched(tmp_path)


def test_ids_say_what_they_name_and_keep_the_root() -> None:
    """The root is in a path id, since a source ``gen.c`` and a build ``gen.c`` differ."""
    source = RootedPath(root="source", path="gen.c")
    built = RootedPath(root="build", path="gen.c")
    assert target_node_id("a::@1") == "target:a::@1"
    assert file_node_id(built) == "file:build:gen.c"
    assert file_node_id(source) != file_node_id(built)
    assert compile_id("a::@1", source) == "compile:a::@1:source:gen.c"
    assert link_id("a::@1") == "link:a::@1"
    assert ctest_id("t1") == "test:t1"
    assert INSTALL_ID == "install"


def test_a_custom_id_does_not_depend_on_the_order_of_outputs() -> None:
    """Outputs are sorted, so two runs name the same command alike."""
    assert custom_id((LIB, GEN)) == custom_id((GEN, LIB)) == "custom:build:gen_b.c,build:libb.dylib"
    assert unkeyed_custom_id("build:9") == "custom:#build:9"
    with pytest.raises(ValueError, match="no stable id"):
        custom_id(())


def test_an_action_spans_from_its_first_start_to_its_last_end() -> None:
    """A two-command link (ar, then ranlib) covers both, gap included."""
    commands = {c.id: c for c in (command("build:1", 100, 30), command("build:2", 150, 20))}
    action = next(e.node for e in full().graph.nodes if isinstance(e.node, ActionNode))
    assert action_span(replace(action, commands=("build:1", "build:2")), commands) == (100, 170)
    with pytest.raises(KeyError):
        action_span(replace(action, commands=("build:9",)), commands)
    with pytest.raises(ValueError, match="no commands"):
        action_span(replace(action, commands=()), commands)
