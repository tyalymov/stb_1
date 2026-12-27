"""How the ``clang`` plugin ends in the report: its status, its warnings, its hints."""

from __future__ import annotations

from pathlib import Path

import pytest

from longpole.paths import RootedPath
from longpole.plugins import clang
from longpole.plugins.api import EnrichContext
from longpole.plugins.clang.trace import TraceSummary
from tests.support.clang import total, trace, traced, two_traces
from tests.support.text import normalize


def test_the_status_and_the_warnings_are_rows_of_the_report(tmp_path: Path) -> None:
    """A plugin that warns has its warnings in ``warnings`` with source ``plugin``."""
    report = traced(tmp_path, {})
    assert report.rows("SELECT name, status, message FROM plugins") == [("clang", "ok", None)]
    ((source, name, text),) = report.rows(
        "SELECT w.source, p.name, w.text FROM warnings w JOIN plugins p ON p.id = w.plugin_id"
    )
    assert (source, name) == ("plugin", "clang")
    assert "pass -ftime-trace to Clang" in str(text)


def test_two_traced_compiles_give_no_warning(tmp_path: Path) -> None:
    """Everything the plugin measured is in the graph, and it has nothing to say."""
    report = traced(tmp_path, two_traces())
    assert (report.clang_status, report.clang_warnings) == ("ok", ())
    assert report.discovered()


def test_a_compile_without_a_trace_gives_no_warning(tmp_path: Path) -> None:
    """The second compile has no trace; one traced compile is enough."""
    assert traced(tmp_path, {1: two_traces()[1]}).clang_warnings == ()


def test_include_time_without_include_events_gives_the_granularity_hint(tmp_path: Path) -> None:
    """The compiler spent time in includes, but all were under the granularity."""
    report = traced(tmp_path, {1: trace(total("Source", 300))})
    (hint,) = report.clang_warnings
    assert "-ftime-trace-granularity" in hint


def test_traces_of_files_without_includes_give_no_granularity_hint(tmp_path: Path) -> None:
    """A trace with no include time at all is not a granularity problem."""
    assert traced(tmp_path, {1: trace()}).clang_warnings == ()


def test_a_failure_after_the_graph_is_filled_leaves_nothing_of_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its header files, discovered reads and ext go; the report names the failure."""
    add_trace = clang._add_trace  # pyright: ignore[reportPrivateUsage]

    def boom(
        ctx: EnrichContext,
        action: object,
        command: clang._Command,  # pyright: ignore[reportPrivateUsage]
        summary: TraceSummary,
        headers: dict[RootedPath, tuple[int, int, int]],
    ) -> None:
        add_trace(ctx, action, command, summary, headers)  # pyright: ignore[reportArgumentType]
        if command.key == "build:2":  # the last trace is in the report
            raise RuntimeError("boom")

    monkeypatch.setattr(clang, "_add_trace", boom)
    report = traced(tmp_path, two_traces())
    ((name, status, message),) = report.rows("SELECT name, status, message FROM plugins")
    assert (name, status) == ("clang", "failed")
    assert "RuntimeError: boom" in normalize(str(message))
    assert report.rows("SELECT COUNT(*) FROM nodes WHERE plugin_id IS NOT NULL") == [(0,)]
    assert report.rows("SELECT COUNT(*) FROM edges WHERE plugin_id IS NOT NULL") == [(0,)]
    assert report.rows("SELECT COUNT(*) FROM ext") == [(0,)]
    assert report.discovered() == {}
