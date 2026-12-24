"""How the ``clang`` plugin builds its part of the graph: phases, header files, discovered reads."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from longpole.graph import CORE
from longpole.graphtypes import Reason
from longpole.paths import PathRoots, RootedPath
from longpole.plugins import registry
from longpole.plugins.api import EnrichContext
from longpole.plugins.clang import NO_TRACES_HINT, PLUGIN
from tests.support.clang import (
    LIGHT,
    discovered,
    pair,
    total,
    trace,
    traced,
    two_traces,
    with_clang,
)
from tests.support.plugins import Probe
from tests.support.runs import Analysed, analysed, command, run_of


def _status(result: Analysed) -> str:
    return next(p.status for p in result.report.plugins if p.id == "clang")


def test_two_traced_compiles_read_one_file_node_per_header(tmp_path: Path) -> None:
    """Each compile gets ext and a discovered read per header; a header seen twice is one node."""
    result = traced(tmp_path, two_traces())
    assert _status(result) == "ok"
    headers = {e.node.id for e in result.graph.nodes if e.node.type == "file" and e.by == "clang"}
    assert sorted(headers) == [
        "file:external:/sdk/usr/include/vector",
        "file:source:include/heavy.hpp",
        "file:source:include/light.hpp",
    ]
    edges = discovered(result)
    assert len(edges) == 4
    heavy = edges["file:source:include/heavy.hpp", "compile:app:source:a.cpp"]
    assert heavy.by == "clang"
    assert heavy.edge.origin == "measured"
    assert heavy.edge.reason.facts == ("command:build:1",)
    assert heavy.ext["clang"] == {"us": 3000, "self_us": 3000, "count": 1}
    assert heavy.edge.reason.text == "compiling a.cpp spent 3.0 ms in heavy.hpp (-ftime-trace)"
    assert ("file:source:include/heavy.hpp", "compile:app:source:b.cpp") in edges
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:b.cpp")
    assert action.ext["clang"] == {
        "compiler_us": 2500,
        "frontend_us": None,
        "backend_us": None,
        "headers_us": None,
        "headers": 1,
        "phases": [],
    }


def test_a_header_the_build_wrote_is_read_through_the_core_node(tmp_path: Path) -> None:
    """A custom command wrote gen.h: the compile reads that node, which stays the core's."""
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair("/b/gen.h", 0, 10)), encoding="utf-8")
    result = with_clang(
        run_of(
            command("build:1", "custom", outputs=("gen.h",)),
            command("build:2", "compile", start=10, target="app", source="a.cpp", trace=file),
        )
    )
    assert _status(result) == "ok"
    assert list(discovered(result)) == [("file:build:gen.h", "compile:app:source:a.cpp")]
    (node,) = (e for e in result.graph.nodes if e.node.id == "file:build:gen.h")
    assert node.by == CORE


def test_a_header_read_another_plugin_added_keeps_that_edge(tmp_path: Path) -> None:
    """The graph takes one reads edge per pair, so clang skips the pair and stays ok."""
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair(LIGHT, 0, 10)), encoding="utf-8")
    compile_ = "compile:app:source:a.cpp"

    def add_read(ctx: EnrichContext) -> None:
        ctx.add_edge(
            "reads",
            ctx.file(RootedPath(root="source", path="include/light.hpp")),
            compile_,
            origin="matched",
            kind="discovered",
            reason=Reason(text="a.cpp includes light.hpp", facts=("command:build:1",)),
        )

    run = run_of(command("build:1", "compile", target="app", source="a.cpp", trace=file))
    result = analysed(run, Probe("acme.headers", add_read), PLUGIN)
    assert _status(result) == "ok"
    (edge,) = discovered(result).values()
    assert (edge.by, edge.ext) == ("acme.headers", {})
    action = next(e for e in result.graph.nodes if e.node.id == compile_)
    assert action.ext["clang"]["headers"] == 1  # pyright: ignore[reportIndexIssue]


def test_the_compiles_own_source_in_the_trace_gets_no_discovered_read(tmp_path: Path) -> None:
    """The core already has the source read as explicit, so the header list leaves it out."""
    text = trace(*pair("/s/a.cpp", 0, 10), *pair(LIGHT, 20, 30))
    result = traced(tmp_path, {1: text})
    assert _status(result) == "ok"
    assert list(discovered(result)) == [
        ("file:source:include/light.hpp", "compile:app:source:a.cpp")
    ]
    reads = [
        e.edge.kind
        for e in result.graph.edges
        if e.edge.type == "reads" and e.edge.source == "file:source:a.cpp"
    ]
    assert reads == ["explicit"]
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:a.cpp")
    assert action.ext["clang"]["headers"] == 1  # pyright: ignore[reportIndexIssue]


def test_a_relative_header_path_is_joined_to_the_compile_directory(tmp_path: Path) -> None:
    """The working directory of the compile is the build tree, so the path is read from there."""
    text = trace(*pair("../inc/x.h", 0, 10))
    result = traced(tmp_path, {1: text})
    assert ("file:external:/inc/x.h", "compile:app:source:a.cpp") in discovered(result)


@pytest.mark.parametrize(
    ("first", "second", "header", "name"),
    [
        ("/s/include/x.h", "../s/include/x.h", "file:source:include/x.h", "x.h"),
        ("/b/sub/../gen.h", "gen.h", "file:build:gen.h", "gen.h"),
    ],
    ids=["absolute-and-relative", "dotdot-and-relative"],
)
def test_two_spellings_of_one_header_are_one_read_with_the_times_added(
    tmp_path: Path, first: str, second: str, header: str, name: str
) -> None:
    """The first spelling includes light.hpp, so its ``us`` and ``self_us`` differ.

    The reason quotes the inclusive ``us`` of both spellings together.
    """
    text = trace(*pair(first, 0, 3000), *pair(LIGHT, 1000, 2000), *pair(second, 5000, 6500))
    result = traced(tmp_path, {1: text})
    reads = [e for e in result.graph.edges if e.edge.source == header]
    assert len(reads) == 1
    (read,) = reads
    assert read.ext["clang"] == {"us": 4500, "self_us": 3500, "count": 2}
    assert read.edge.reason.text == f"compiling a.cpp spent 4.5 ms in {name} (-ftime-trace)"


def test_a_relative_header_without_a_compile_directory_is_skipped(tmp_path: Path) -> None:
    """With no build tree in the header, a relative path has nothing to be joined to."""
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair("x.h", 0, 10), *pair(LIGHT, 20, 30)), encoding="utf-8")
    run = run_of(command("build:1", "compile", target="app", source="a.cpp", trace=file))
    result = with_clang(replace(run, header=replace(run.header, tree=None)))
    assert _status(result) == "ok"
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert status.warnings == ("build:1: header x.h skipped, no base directory",)
    assert list(discovered(result)) == [
        ("file:source:include/light.hpp", "compile:app:source:a.cpp")
    ]


@pytest.mark.parametrize(
    ("text", "warning"),
    [
        (None, "trace of build:1 skipped"),
        ("{not json", "trace of build:1 skipped"),
        ("[]", "no traceEvents"),
    ],
    ids=["missing-file", "bad-json", "other-format"],
)
def test_an_unusable_trace_is_a_warning_and_the_plugin_stays_ok(
    tmp_path: Path, text: str | None, warning: str
) -> None:
    """A pruned file, bad JSON and another compiler's format are skipped."""
    result = traced(tmp_path, {1: text})
    assert _status(result) == "ok"
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert any(warning in w for w in status.warnings)
    assert discovered(result) == {}


def test_a_trace_of_a_command_without_a_compile_action_is_skipped(tmp_path: Path) -> None:
    """A link command with a trace file makes no compile action, so its trace is not read."""
    file = tmp_path / "trace.json"
    file.write_text(two_traces()[1], encoding="utf-8")
    result = with_clang(run_of(command("build:1", "link", target="app", trace=file)))
    assert _status(result) == "ok"
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert status.warnings == (
        "trace of build:1 belongs to no compile action, skipped",
        NO_TRACES_HINT,
    )
    assert discovered(result) == {}


def test_a_second_trace_for_one_action_is_skipped(tmp_path: Path) -> None:
    """Two compiles of ``a.cpp`` make one action: the first trace stays, the second warns."""
    traces = two_traces()
    files = [tmp_path / "trace1.json", tmp_path / "trace2.json"]
    for file, text in zip(files, (traces[1], traces[2]), strict=True):
        file.write_text(text, encoding="utf-8")
    compiles = (
        command(f"build:{n}", "compile", start=n, target="app", source="a.cpp", trace=file)
        for n, file in enumerate(files, start=1)
    )
    result = with_clang(run_of(*compiles))
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert status.warnings == (
        "compile:app:source:a.cpp has more than one trace; kept the first, "
        "skipped the one of build:2",
    )
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:a.cpp")
    assert action.ext["clang"]["compiler_us"] == 5000  # pyright: ignore[reportIndexIssue]


def test_clang_is_installed_but_not_built_in() -> None:
    """It is found through the package's entry point, so it runs only when selected."""
    entries = registry.available()["clang"]
    assert [ep.value for ep in entries] == ["longpole.plugins.clang:PLUGIN"]
    assert "clang" not in {ep.name for ep in registry.BUILTIN}


def test_importing_the_plugin_stays_cheap() -> None:
    """A fresh interpreter loads it without networkx or rich, as docs/plugins.md shows."""
    code = (
        "import sys, longpole.plugins.clang; "
        "sys.exit(1 if {'networkx', 'rich'} & set(sys.modules) else 0)"
    )
    assert subprocess.run([sys.executable, "-I", "-c", code], check=False).returncode == 0


def test_core_selection_does_not_import_the_plugin() -> None:
    """Loading every built-in plugin leaves ``longpole.plugins.clang`` out of ``sys.modules``."""
    code = (
        "import sys; from longpole.plugins import registry; "
        "[registry.load(eps) for name, eps in registry.available().items() "
        "if name.startswith('core.')]; "
        "sys.exit(1 if 'longpole.plugins.clang' in sys.modules else 0)"
    )
    assert subprocess.run([sys.executable, "-I", "-c", code], check=False).returncode == 0


def test_all_phases_of_a_compile_are_stored(tmp_path: Path) -> None:
    """The action keeps every phase of the trace, however many there are."""
    text = trace(*(total(f"P{n:02d}", n + 1) for n in range(30)))
    result = traced(tmp_path, {1: text})
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:a.cpp")
    clang_ext: dict[str, Any] = action.ext["clang"]  # pyright: ignore[reportAssignmentType]
    assert len(clang_ext["phases"]) == 30


@pytest.mark.parametrize(
    "text",
    [
        '{"traceEvents": [{"name": "Total X", "ph": "X", "dur": 1e999, "args": {"count": 1}}]}',
        '{"traceEvents": [{"name": "Source", "ph": "X", "ts": Infinity, "dur": 1}]}',
        "[" * 100_000 + "]" * 100_000,
    ],
    ids=["huge-total", "infinite-ts", "deep-nesting"],
)
def test_an_odd_trace_is_a_warning_for_that_trace_only(tmp_path: Path, text: str) -> None:
    """A number or nesting that cannot be read does not fail the plugin or the other traces."""
    traces = {1: text, 2: two_traces()[2]}
    result = traced(tmp_path, traces)
    assert _status(result) == "ok"
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert len(status.warnings) <= 1
    assert ("file:source:include/heavy.hpp", "compile:app:source:b.cpp") in discovered(result)


def test_header_ids_do_not_depend_on_a_symlink_that_is_gone(tmp_path: Path) -> None:
    """The source dir was configured as ``link``, which is resolved to ``real`` in the run.

    The trace spells headers through ``link``. The link does not exist at
    analyze, and the ids are still ``source:``, from the spellings the run's roots kept.
    """
    link, real = tmp_path / "link", tmp_path / "real"
    spelled = trace(*pair(f"{link}/include/x.hpp", 0, 10))
    roots = PathRoots(source=(str(link), str(real)), build=("/b",))
    result = traced(tmp_path, {1: spelled}, roots=roots)
    assert {header for header, _ in discovered(result)} == {"file:source:include/x.hpp"}


def test_the_plugin_never_asks_the_file_system_about_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A header outside both trees is external, as written and normalized, without realpath."""
    import os

    def refuse(path: str) -> str:
        raise AssertionError(f"realpath({path!r}) at analyze")

    monkeypatch.setattr(os.path, "realpath", refuse)
    text = trace(*pair("/sdk/x/../y.h", 0, 10), *pair("/s/include/z.h", 0, 10))
    result = traced(tmp_path, {1: text})
    headers = {header for header, _ in discovered(result)}
    assert headers == {"file:external:/sdk/y.h", "file:source:include/z.h"}
