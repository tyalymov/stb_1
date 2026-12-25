"""What the ``clang`` plugin leaves in the report: its status, its warnings, no section."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from longpole.graphtypes import ActionNode
from longpole.model import PluginStatus
from longpole.plugins import clang
from longpole.plugins.api import EnrichContext
from longpole.plugins.clang import ID, NO_HEADERS_HINT, NO_TRACES_HINT
from longpole.run import Command
from tests.support.clang import discovered, total, trace, traced, two_traces
from tests.support.runs import Analysed
from tests.support.text import normalize


def _status(result: Analysed) -> PluginStatus:
    (status,) = (s for s in result.report.plugins if s.id == ID)
    return status


def test_the_plugin_fills_the_graph_and_writes_no_section(tmp_path: Path) -> None:
    """Everything it measured is in the graph; the report holds only the core sections."""
    result = traced(tmp_path, two_traces())
    assert (_status(result).status, _status(result).warnings) == ("ok", ())
    assert discovered(result)
    assert [s for s in result.report.sections if not s.startswith("core.")] == []


def test_a_compile_without_a_trace_gives_no_warning(tmp_path: Path) -> None:
    """The second compile has no trace; one traced compile is enough."""
    result = traced(tmp_path, {1: two_traces()[1]})
    assert _status(result).warnings == ()


def test_no_traces_gives_the_flag_hint(tmp_path: Path) -> None:
    """Without any trace the plugin says how to get one."""
    result = traced(tmp_path, {})
    assert _status(result).warnings == (NO_TRACES_HINT,)


def test_include_time_without_include_events_gives_the_granularity_hint(tmp_path: Path) -> None:
    """The compiler spent time in includes, but all were under the granularity."""
    result = traced(tmp_path, {1: trace(total("Source", 300))})
    assert _status(result).warnings == (NO_HEADERS_HINT,)


def test_traces_of_files_without_includes_give_no_granularity_hint(tmp_path: Path) -> None:
    """A trace with no include time at all is not a granularity problem."""
    result = traced(tmp_path, {1: trace()})
    assert _status(result).warnings == ()


def test_a_failure_after_the_graph_is_filled_leaves_nothing_of_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its header files, discovered reads and ext go; the report names the failure."""
    add_trace = clang._add_trace  # pyright: ignore[reportPrivateUsage]

    def boom(ctx: EnrichContext, action: ActionNode, command: Command, *rest: Any) -> None:
        add_trace(ctx, action, command, *rest)
        if command.id == "build:2":  # the last trace is in the graph
            raise RuntimeError("boom")

    monkeypatch.setattr(clang, "_add_trace", boom)
    result = traced(tmp_path, two_traces())
    status = _status(result)
    assert status.status == "failed"
    assert "RuntimeError: boom" in normalize(status.message or "")
    assert [e for e in result.graph.nodes if e.by == ID or ID in e.ext] == []
    assert discovered(result) == {}
