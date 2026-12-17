"""The engine orders a stage's plugins by ``requires`` and keeps one failure from spreading."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from longpole.errors import PluginError
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import CAPTURE, CaptureContext, CaptureHook, Plugin

CTX = CaptureContext(
    index=Path("index.json"),
    hook="manual",
    build_dir=Path("build"),
    data_dir=Path("data"),
    snippets=(),
    raw_dir=Path("raw"),
)


def _run(plugins: Sequence[Plugin], **kwargs: Any) -> tuple[tuple[PluginStatus, ...], list[str]]:
    """Run the capture stage; also give the ids whose hook was called, in order."""
    calls: list[str] = []

    def invoke(hook: CaptureHook) -> tuple[str, ...]:
        calls.append(hook.id)
        return hook.capture(CTX)

    return engine.run_stage(CAPTURE, plugins, invoke, **kwargs), calls


@dataclass
class Fake:
    """A plugin with the capture hook."""

    id: str
    requires: tuple[str, ...] = ()
    fail: bool = False
    version: str = "1"
    api_version: int = 1

    def capture(self, ctx: CaptureContext) -> tuple[str, ...]:
        """Warn, or fail on request."""
        assert ctx is CTX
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


def test_a_requirement_outside_the_selection_plays_no_part_in_the_order() -> None:
    """It is a requirement on the stage's input, checked when the stage runs."""
    plugins = [Fake("b", ("a",)), Fake("c", ("b", "elsewhere"))]
    assert _ids(engine.order(plugins)) == ["b", "c"]


def test_a_cycle_is_named() -> None:
    """A cycle is refused with its members, not the plugins that merely wait on it."""
    plugins = [Fake("a", ("b",)), Fake("b", ("c",)), Fake("c", ("b",)), Fake("d")]
    with pytest.raises(PluginError, match=r"cycle: b -> c -> b"):
        engine.order(plugins)


def test_a_plugin_that_requires_itself_is_a_cycle() -> None:
    """The smallest cycle is named too."""
    with pytest.raises(PluginError, match=r"cycle: a -> a"):
        engine.order([Fake("a", ("a",))])


def test_a_requirement_listed_twice_counts_once() -> None:
    """Duplicates in requires must not leave the plugin waiting for ever."""
    plugins = [Fake("b", ("a", "a")), Fake("a")]
    assert _ids(engine.order(plugins)) == ["a", "b"]


def test_a_failure_skips_everything_that_needs_it_and_nothing_else() -> None:
    """Skips follow requirements transitively; independent plugins still run."""
    plugins = [Fake("a", fail=True), Fake("b", ("a",)), Fake("c", ("b",)), Fake("d")]
    statuses, calls = _run(plugins)
    assert calls == ["a", "d"]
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


def test_a_selected_plugin_without_the_hook_is_a_requirement_on_the_input() -> None:
    """Being selected does nothing for it here; only an earlier stage's record counts."""
    plugins: list[Plugin] = [NoHook("b"), Fake("c", ("b",))]
    statuses, calls = _run(plugins)
    assert [(s.id, s.status, s.message) for s in statuses] == [
        ("c", "skipped", "needs b, which has no record in an earlier stage")
    ]
    assert calls == []
    statuses, calls = _run(plugins, prior={"b": "ok"})
    assert [s.status for s in statuses] == ["ok"] and calls == ["c"]


def test_a_skip_names_the_earlier_failure_it_goes_back_to() -> None:
    """A chain inside the stage carries the root cause from the input on."""
    plugins: list[Plugin] = [Fake("b", ("a",)), Fake("c", ("b",))]
    statuses, _ = _run(plugins, prior={"a": "failed"})
    assert [s.message for s in statuses] == [
        "needs a, which failed in an earlier stage",
        "needs a, which failed in an earlier stage",
    ]


def test_a_failed_requirement_is_named_before_a_skipped_one() -> None:
    """The reason points at the root cause, even when the skipped plugin sorts first."""
    plugins = [
        Fake("z", fail=True),
        Fake("a", ("z",)),
        Fake("b", fail=True),
        Fake("c", ("a", "b")),
    ]
    statuses, _ = _run(plugins)
    assert statuses[3].message == "needs b, which failed"


def test_a_hook_that_returns_no_warnings_tuple_has_failed() -> None:
    """A plugin returning None is a failure with a message, not a crash later on."""
    statuses = engine.run_stage(CAPTURE, [Fake("a")], lambda _: cast(Any, None))
    assert [(s.status, s.message) for s in statuses] == [
        ("failed", "TypeError: capture hook returned NoneType, not a tuple of warnings")
    ]


def test_on_failure_runs_for_each_failed_plugin_before_the_next_one_starts() -> None:
    """A raise and a wrong return type both count; ok and skipped plugins are not reported."""
    events: list[str] = []

    def invoke(hook: CaptureHook) -> tuple[str, ...]:
        events.append(f"run {hook.id}")
        return cast(Any, None) if hook.id == "wrong" else hook.capture(CTX)

    plugins = [
        Fake("raises", fail=True),
        Fake("wrong"),
        Fake("fine"),
        Fake("needs", requires=("raises",)),
    ]
    engine.run_stage(CAPTURE, plugins, invoke, on_failure=lambda i: events.append(f"undo {i}"))
    assert events == ["run raises", "undo raises", "run wrong", "undo wrong", "run fine"]


def test_a_plugin_that_exits_has_failed_too() -> None:
    """SystemExit from plugin code must not end the callback."""

    def invoke(hook: CaptureHook) -> tuple[str, ...]:
        raise SystemExit(3)

    statuses = engine.run_stage(CAPTURE, [Fake("a")], invoke)
    assert [(s.status, s.message) for s in statuses] == [("failed", "SystemExit: 3")]


def test_a_requirement_that_failed_in_an_earlier_stage_skips_the_plugin() -> None:
    """The outcomes of earlier stages seed the skip rule."""
    plugins: list[Plugin] = [NoHook("a"), Fake("b", ("a",))]
    statuses, calls = _run(plugins, prior={"a": "failed"})
    assert [(s.id, s.status, s.message) for s in statuses] == [
        ("b", "skipped", "needs a, which failed in an earlier stage")
    ]
    assert calls == []


def test_two_plugins_with_one_id_are_refused_by_name() -> None:
    """A duplicate id is a clear error, not a crash in the cycle finder."""
    with pytest.raises(PluginError, match="plugin id a is given more than once"):
        engine.order([Fake("a"), Fake("b", ("a",)), Fake("a")])


def test_a_requirement_outside_the_selection_runs_only_if_a_prior_stage_says_ok() -> None:
    """Unknown to both the selection and the earlier stages means it did not run: skipped."""
    plugins: list[Plugin] = [Fake("b", ("a",))]
    statuses, calls = _run(plugins)
    assert [(s.status, s.message) for s in statuses] == [
        ("skipped", "needs a, which has no record in an earlier stage")
    ]
    assert calls == []
    statuses, calls = _run(plugins, prior={"a": "ok"})
    assert [s.status for s in statuses] == ["ok"] and calls == ["b"]
