"""The ``clang`` plugin's enrich hook: traces become phases, header nodes and include edges."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.enrich import enrich_run
from longpole.enriched import Enriched
from longpole.plugins import core_actions, registry
from longpole.plugins.clang import PLUGIN
from longpole.run import Attachment, Run
from tests.support.runs import CMakeStandIn, command, run_of

HEAVY = "/s/include/heavy.hpp"
LIGHT = "/s/include/light.hpp"
SDK = "/sdk/usr/include/vector"


def _pair(path: str, start: int, end: int) -> list[dict[str, object]]:
    common: dict[str, object] = {"pid": 1, "tid": 1, "cat": "Source", "id": 0, "name": "Source"}
    return [
        {**common, "ph": "b", "ts": start, "args": {"detail": path}},
        {**common, "ph": "e", "ts": end},
    ]


def _trace(*events: object, compiler: int = 5000) -> str:
    total = {"pid": 1, "tid": 9, "ph": "X", "ts": 0, "name": "Total ExecuteCompiler"}
    return json.dumps({"traceEvents": [*events, {**total, "dur": compiler, "args": {"count": 1}}]})


def _attachment(n: int, command_id: str | None, kind: str = "cmake-compile-trace") -> Attachment:
    return Attachment(
        id=f"core.cmake/{n}",
        kind=kind,
        plugin="core.cmake",
        path=f"trace{n}.json",
        command=command_id,
    )


def _enrich(tmp_path: Path, traces: dict[int, str], attachments: list[Attachment]) -> Enriched:
    for n, text in traces.items():
        (tmp_path / f"trace{n}.json").write_text(text, encoding="utf-8")
    run: Run = run_of(
        command("build:1", "compile", target="app", source="a.cpp"),
        command("build:2", "compile", target="app", source="b.cpp"),
    )
    run = replace(run, attachments=tuple(attachments))
    plugins = [CMakeStandIn(), core_actions.PLUGIN, PLUGIN]
    return enrich_run(run, plugins, store_root=tmp_path)


def _status(result: Enriched) -> str:
    return next(p.status for p in result.plugins if p.id == "clang")


def _two_traces() -> dict[int, str]:
    return {
        1: _trace(*_pair(LIGHT, 100, 200), *_pair(HEAVY, 300, 3300), *_pair(SDK, 10, 90)),
        2: _trace(*_pair(HEAVY, 0, 2000), compiler=2500),
    }


def test_two_traced_compiles_share_header_nodes_and_get_measured_edges(tmp_path: Path) -> None:
    """Each compile gets ext and an edge per header; a header seen twice is one node."""
    result = _enrich(
        tmp_path,
        _two_traces(),
        [_attachment(1, "build:1"), _attachment(2, "build:2")],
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
    trace = _trace(*_pair("../inc/x.h", 0, 10))
    result = _enrich(tmp_path, {1: trace}, [_attachment(1, "build:1")])
    assert "clang.header:external:/inc/x.h" in {e.node.id for e in result.graph.nodes}


@pytest.mark.parametrize(
    ("traces", "attachments", "warning"),
    [
        ({}, [_attachment(1, "build:1")], "trace core.cmake/1 skipped"),
        ({1: "{not json"}, [_attachment(1, "build:1")], "trace core.cmake/1 skipped"),
        ({1: "[]"}, [_attachment(1, "build:1")], "no traceEvents"),
        ({1: _trace()}, [_attachment(1, None)], "belongs to no compile action"),
        ({1: _trace()}, [_attachment(1, "build:9")], "belongs to no compile action"),
    ],
    ids=["missing-file", "bad-json", "other-format", "no-command", "unknown-command"],
)
def test_an_unusable_trace_is_a_warning_and_the_plugin_stays_ok(
    tmp_path: Path, traces: dict[int, str], attachments: list[Attachment], warning: str
) -> None:
    """A pruned file, bad JSON, another compiler's format and a stray trace are skipped."""
    result = _enrich(tmp_path, traces, attachments)
    assert _status(result) == "ok"
    (status,) = (p for p in result.plugins if p.id == "clang")
    assert any(warning in w for w in status.warnings)
    assert not [e for e in result.graph.nodes if e.node.type == "clang.header"]


def test_an_attachment_of_another_kind_is_ignored(tmp_path: Path) -> None:
    """Only ``cmake-compile-trace`` files are read; nothing is said about the others."""
    result = _enrich(
        tmp_path, {1: _two_traces()[1]}, [_attachment(1, "build:1", kind="cmake-content")]
    )
    (status,) = (p for p in result.plugins if p.id == "clang")
    assert status.warnings == ()
    assert not [e for e in result.graph.nodes if e.node.type == "clang.header"]


def test_a_second_trace_for_one_action_is_skipped(tmp_path: Path) -> None:
    """The first trace stays; the second one only adds a warning."""
    traces = _two_traces()
    result = _enrich(tmp_path, traces, [_attachment(1, "build:1"), _attachment(2, "build:1")])
    (status,) = (p for p in result.plugins if p.id == "clang")
    assert any("more than one trace" in w for w in status.warnings)
    action = next(e for e in result.graph.nodes if e.node.id == "compile:app:source:a.cpp")
    assert action.ext["clang"]["attachment"] == "core.cmake/1"  # pyright: ignore[reportIndexIssue]


def test_clang_is_installed_but_not_built_in() -> None:
    """It is found through the package's entry point, so a plain ``core.*`` never selects it."""
    entries = registry.available()["clang"]
    assert [ep.value for ep in entries] == ["longpole.plugins.clang:PLUGIN"]
    assert "clang" not in {ep.name for ep in registry.BUILTIN}


def test_importing_the_plugin_stays_cheap() -> None:
    """A fresh interpreter loads it without networkx, jsonschema or rich."""
    code = (
        "import sys, longpole.plugins.clang as c; "
        "heavy = {'networkx', 'jsonschema', 'rich'} & set(sys.modules); "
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
