"""The files step of the graph joins actions, files and targets by measured facts."""

from __future__ import annotations

from longpole.graphtypes import FileNode
from longpole.run import Run
from tests.support.runs import (
    Analysed,
    analysed,
    command,
    core_warnings,
    listed_test,
    run_of,
    target,
)
from tests.support.text import normalize


def _analyze(run: Run) -> Analysed:
    return analysed(run)


def _edges(result: Analysed, type_: str) -> dict[tuple[str, str], tuple[str, tuple[str, ...]]]:
    return {
        (e.edge.source, e.edge.target): (e.edge.origin, e.edge.reason.facts)
        for e in result.graph.edges
        if e.edge.type == type_
    }


def _files(result: Analysed) -> dict[str, FileNode]:
    return {e.node.id: e.node for e in result.graph.nodes if isinstance(e.node, FileNode)}


LIB = target("a::@1", "a", artifacts=("liba.a",))


def test_a_compile_reads_its_source_and_writes_its_object() -> None:
    """Both edges are measured and point at the command that did it; the read is explicit."""
    result = _analyze(
        run_of(
            command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
            targets=[LIB],
        )
    )
    action = "compile:a::@1:source:a.c"
    assert _edges(result, "reads") == {
        ("file:source:a.c", action): ("measured", ("command:build:1",))
    }
    assert _edges(result, "writes") == {
        (action, "file:build:a.o"): ("measured", ("command:build:1",))
    }
    assert [e.edge.kind for e in result.graph.edges if e.edge.type == "reads"] == ["explicit"]
    assert _files(result)["file:build:a.o"].size == 100
    assert _files(result)["file:source:a.c"].size is None
    assert all(e.by == "core" for e in result.graph.edges)


def test_the_link_output_and_the_artifact_are_one_node() -> None:
    """The File API's artifact and the link's output name the same path."""
    result = _analyze(
        run_of(command("build:1", "link", target="a", outputs=("liba.a",)), targets=[LIB])
    )
    assert _edges(result, "writes") == {
        ("link:a::@1", "file:build:liba.a"): ("measured", ("command:build:1",))
    }
    assert _edges(result, "artifact_of") == {
        ("file:build:liba.a", "target:a::@1"): ("measured", ("target:a::@1",))
    }
    assert [i for i in _files(result) if i.endswith("liba.a")] == ["file:build:liba.a"]


def test_every_command_that_wrote_a_file_is_a_fact_of_its_edge() -> None:
    """``ar`` and ``ranlib`` both write the archive."""
    result = _analyze(
        run_of(
            command("build:1", "link", start=0, target="a", outputs=("liba.a",)),
            command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
            targets=[LIB],
        )
    )
    assert _edges(result, "writes")[("link:a::@1", "file:build:liba.a")][1] == (
        "command:build:1",
        "command:build:2",
    )


def test_a_file_written_by_two_actions_warns_and_takes_its_size_from_the_later() -> None:
    """Two custom commands with different outputs list one file; the last to end sizes it."""
    first = command("build:1", "custom", start=0, outputs=("g.c", "shared.h"))
    second = command("build:2", "custom", start=50, outputs=("h.c", "shared.h"))
    result = _analyze(run_of(first, second))
    assert len(_edges(result, "writes")) == 4
    [warning] = (normalize(w) for w in core_warnings(result.report, "graph"))
    assert "build:shared.h is written by" in warning
    assert "custom:build:g.c,build:shared.h" in warning
    assert "custom:build:h.c,build:shared.h" in warning
    assert _files(result)["file:build:shared.h"].size == 100


def test_the_size_comes_from_the_writer_that_ended_last() -> None:
    """The file is as the last writer left it, whichever was listed first."""
    early = command("build:1", "custom", start=0, duration=10, outputs=("x.h",))
    late = command("build:2", "custom", start=100, duration=10, outputs=("x.h", "y.h"))
    result = _analyze(run_of(late, early))
    assert _files(result)["file:build:x.h"].size == 100


def test_an_imported_target_has_no_artifact_edge_and_a_test_listing_adds_nothing() -> None:
    """Imported artifacts are outside the build; a listed test that did not run adds nothing."""
    imported = target("i::@2", "i", imported=True, artifacts=("libi.a",))
    result = _analyze(run_of(targets=[imported], tests=[listed_test("t")]))
    assert result.graph.edges == ()
    assert result.graph.nodes == ()
