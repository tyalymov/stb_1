"""The engine orders a stage's plugins by ``requires`` and keeps one failure from spreading."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from longpole.errors import PluginError
from longpole.plugins import engine
from longpole.plugins.api import CaptureContext, Plugin

CTX = CaptureContext(
    index=Path("index.json"),
    hook="manual",
    build_dir=Path("build"),
    data_dir=Path("data"),
    snippets=(),
    raw_dir=Path("raw"),
)
CALLS: list[str] = []
"""Ids of the fakes whose hook ran, in order."""


@pytest.fixture(autouse=True)
def _clear_calls() -> Iterator[None]:
    """Start each test with no recorded calls."""
    CALLS.clear()
    yield


@dataclass
class Fake:
    """A plugin with the capture hook that records its calls."""

    id: str
    requires: tuple[str, ...] = ()
    fail: bool = False
    version: str = "1"
    api_version: int = 1

    def capture(self, ctx: CaptureContext) -> tuple[str, ...]:
        """Record the call; fail on request."""
        assert ctx is CTX
        CALLS.append(self.id)
        if self.fail:
            raise RuntimeError("boom")
        return (f"warn from {self.id}",)


@dataclass
class NoHook:
    """A plugin that takes no part in capture."""

    id: str
    requires: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1


def _ids(plugins: tuple[Plugin, ...]) -> list[str]:
    """Ids in order."""
    return [plugin.id for plugin in plugins]


def test_requirements_run_first_and_ties_go_by_id() -> None:
    """Dependencies come first; plugins that are free to go run by id."""
    plugins = [Fake("d", ("b", "c")), Fake("c", ("a",)), Fake("b"), Fake("a"), Fake("e")]
    assert _ids(engine.order(plugins)) == ["a", "b", "c", "d", "e"]


def test_a_requirement_outside_the_selection_is_named_with_where_it_is() -> None:
    """The error names both plugins and says whether the missing one could be selected."""
    with pytest.raises(PluginError, match=r"acme requires core\.x.*not installed"):
        engine.order([Fake("acme", ("core.x",))])
    with pytest.raises(PluginError, match=r"acme requires core\.x.*installed but not selected"):
        engine.order([Fake("acme", ("core.x",))], installed={"core.x"})


def test_a_cycle_is_named() -> None:
    """A cycle is refused with its members, not the plugins that merely wait on it."""
    plugins = [Fake("a", ("b",)), Fake("b", ("c",)), Fake("c", ("b",)), Fake("d")]
    with pytest.raises(PluginError, match=r"cycle: b -> c -> b"):
        engine.order(plugins)


def test_a_failure_skips_everything_that_needs_it_and_nothing_else() -> None:
    """Skips follow requirements transitively; independent plugins still run."""
    plugins = [Fake("a", fail=True), Fake("b", ("a",)), Fake("c", ("b",)), Fake("d")]
    statuses = engine.run_stage(engine.CAPTURE, plugins, lambda hook: hook.capture(CTX))
    assert CALLS == ["a", "d"]
    assert [(s.id, s.status) for s in statuses] == [
        ("a", "failed"),
        ("b", "skipped"),
        ("c", "skipped"),
        ("d", "ok"),
    ]
    assert statuses[0].message == "RuntimeError: boom"
    assert statuses[1].message == "needs a, which failed"
    assert statuses[2].message == "needs a, which failed"
    assert statuses[3].warnings == ("warn from d",)


def test_a_plugin_without_the_hook_has_no_status_and_does_not_break_the_chain() -> None:
    """A hookless plugin in the middle passes a failure through without a status of its own."""
    plugins: list[Plugin] = [Fake("a", fail=True), NoHook("b", ("a",)), Fake("c", ("b",))]
    statuses = engine.run_stage(engine.CAPTURE, plugins, lambda hook: hook.capture(CTX))
    assert [(s.id, s.status) for s in statuses] == [("a", "failed"), ("c", "skipped")]
    assert CALLS == ["a"]
