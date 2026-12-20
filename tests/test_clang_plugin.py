"""The ``clang`` plugin's enrich hook: traces become phases, header nodes and include edges."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from longpole.plugins import registry
from longpole.run import Attachment
from tests.support.clang import attachment, pair, total, trace, traced, two_traces
from tests.support.runs import Analysed


def _status(result: Analysed) -> str:
    return next(p.status for p in result.report.plugins if p.id == "clang")


def test_two_traced_compiles_share_header_nodes_and_get_measured_edges(tmp_path: Path) -> None:
    """Each compile gets ext and an edge per header; a header seen twice is one node."""
    result = traced(
        tmp_path,
        two_traces(),
        [attachment(1, "build:1"), attachment(2, "build:2")],
    )
    assert _status(result) == "ok"
    nodes = {e.node.id: e for e in result.graph.nodes if e.node.type == "clang.header"}
    assert sorted(nodes) == [
        "clang.header:external:/sdk/usr/include/vector",
        "clang.header:source:include/heavy.hpp",
        "clang.header:source:include/light.hpp",
    ]
    edges = {
        (e.edge.source, e.edge.target): e
        for e in result.graph.edges
        if e.edge.type == "clang.includes"
    }
    assert len(edges) == 4
    heavy = edges["compile:app:source:a.cpp", "clang.header:source:include/heavy.hpp"]
    assert heavy.edge.origin == "measured"
    assert heavy.edge.reason.facts == ("attachment:core.cmake/1", "command:build:1")
    assert heavy.ext["clang"] == {"us": 3000, "self_us": 3000, "count": 1}
    assert "heavy.hpp" in heavy.edge.reason.text
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:b.cpp")
    assert action.ext["clang"] == {
        "attachment": "core.cmake/2",
        "compiler_us": 2500,
        "frontend_us": None,
        "backend_us": None,
        "headers_us": None,
        "headers": 1,
        "phases": [],
    }


def test_a_relative_header_path_is_joined_to_the_compile_directory(tmp_path: Path) -> None:
    """The working directory of the compile is the build tree, so the path is read from there."""
    text = trace(*pair("../inc/x.h", 0, 10))
    result = traced(tmp_path, {1: text}, [attachment(1, "build:1")])
    assert "clang.header:external:/inc/x.h" in {e.node.id for e in result.graph.nodes}


@pytest.mark.parametrize(
    ("traces", "attachments", "warning"),
    [
        ({}, [attachment(1, "build:1")], "trace core.cmake/1 skipped"),
        ({1: "{not json"}, [attachment(1, "build:1")], "trace core.cmake/1 skipped"),
        ({1: "[]"}, [attachment(1, "build:1")], "no traceEvents"),
        ({1: trace()}, [attachment(1, None)], "belongs to no compile action"),
        ({1: trace()}, [attachment(1, "build:9")], "belongs to no compile action"),
    ],
    ids=["missing-file", "bad-json", "other-format", "no-command", "unknown-command"],
)
def test_an_unusable_trace_is_a_warning_and_the_plugin_stays_ok(
    tmp_path: Path, traces: dict[int, str], attachments: list[Attachment], warning: str
) -> None:
    """A pruned file, bad JSON, another compiler's format and a stray trace are skipped."""
    result = traced(tmp_path, traces, attachments)
    assert _status(result) == "ok"
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert any(warning in w for w in status.warnings)
    assert not [e for e in result.graph.nodes if e.node.type == "clang.header"]


def test_an_attachment_of_another_kind_is_ignored(tmp_path: Path) -> None:
    """Only ``cmake-compile-trace`` files are read; nothing is said about the others."""
    result = traced(
        tmp_path, {1: two_traces()[1]}, [attachment(1, "build:1", kind="cmake-content")]
    )
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert status.warnings == ()
    assert not [e for e in result.graph.nodes if e.node.type == "clang.header"]


def test_a_second_trace_for_one_action_is_skipped(tmp_path: Path) -> None:
    """The first trace stays; the second one only adds a warning."""
    traces = two_traces()
    result = traced(tmp_path, traces, [attachment(1, "build:1"), attachment(2, "build:1")])
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert any("more than one trace" in w for w in status.warnings)
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:a.cpp")
    assert action.ext["clang"]["attachment"] == "core.cmake/1"  # pyright: ignore[reportIndexIssue]


def test_clang_is_installed_but_not_built_in() -> None:
    """It is found through the package's entry point, so a plain ``core.*`` never selects it."""
    entries = registry.available()["clang"]
    assert [ep.value for ep in entries] == ["longpole.plugins.clang:PLUGIN"]
    assert "clang" not in {ep.name for ep in registry.BUILTIN}


def test_importing_the_plugin_stays_cheap() -> None:
    """A fresh interpreter loads it without networkx or rich."""
    code = (
        "import sys, longpole.plugins.clang as c; "
        "heavy = {'networkx', 'rich'} & set(sys.modules); "
        "sys.exit(1 if heavy else 0)"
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
    """The cut belongs to the display, so the action keeps every phase."""
    text = trace(*(total(f"P{n:02d}", n + 1) for n in range(30)))
    result = traced(tmp_path, {1: text}, [attachment(1, "build:1")])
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
    result = traced(tmp_path, traces, [attachment(1, "build:1"), attachment(2, "build:2")])
    assert _status(result) == "ok"
    (status,) = (p for p in result.report.plugins if p.id == "clang")
    assert len(status.warnings) <= 1
    assert "clang.header:source:include/heavy.hpp" in {e.node.id for e in result.graph.nodes}


def test_header_ids_do_not_depend_on_a_symlink_that_is_gone(tmp_path: Path) -> None:
    """The source dir was configured as ``link``, which is resolved to ``real`` in the run.

    The trace spells headers through ``link``. The link does not exist at
    enrich, and the ids are still ``source:``, from the spellings assemble kept.
    """
    link, real = tmp_path / "link", tmp_path / "real"
    spelled = trace(*pair(f"{link}/include/x.hpp", 0, 10))
    result = traced(
        tmp_path,
        {1: spelled},
        [attachment(1, "build:1")],
        header={
            "source_dir": str(real),
            "source_root": str(real),
            "source_spellings": (str(link), str(real)),
        },
    )
    ids = {e.node.id for e in result.graph.nodes if e.node.type == "clang.header"}
    assert ids == {"clang.header:source:include/x.hpp"}


def test_enrich_never_asks_the_file_system_about_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A header outside both trees is external, as written and normalized, without realpath."""
    import os

    def refuse(path: str) -> str:
        raise AssertionError(f"realpath({path!r}) at enrich")

    monkeypatch.setattr(os.path, "realpath", refuse)
    text = trace(*pair("/sdk/x/../y.h", 0, 10), *pair("/s/include/z.h", 0, 10))
    result = traced(tmp_path, {1: text}, [attachment(1, "build:1")])
    ids = {e.node.id for e in result.graph.nodes if e.node.type == "clang.header"}
    assert ids == {"clang.header:external:/sdk/y.h", "clang.header:source:include/z.h"}
