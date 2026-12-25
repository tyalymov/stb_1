"""The engine runs one plugin's hook and says how it ended."""

from __future__ import annotations

from typing import Any, cast

from longpole.plugins import engine
from tests.support.plugins import Probe
from tests.support.text import normalize


def test_a_hook_that_returns_no_warnings_tuple_has_failed() -> None:
    """A plugin returning None is a failure with a message, not a crash later on."""
    status = engine.run("enrich", Probe("acme.a"), lambda: cast(Any, None))
    assert status.status == "failed"
    assert "returned NoneType, not a tuple" in normalize(status.message or "")


def test_a_plugin_that_exits_has_failed_too() -> None:
    """SystemExit from plugin code must not end the command."""

    def leave() -> tuple[str, ...]:
        raise SystemExit(3)

    status = engine.run("enrich", Probe("acme.a"), leave)
    assert status.status == "failed"
    assert "SystemExit: 3" in normalize(status.message or "")


def test_warnings_are_kept() -> None:
    """``run`` keeps what the hook returned."""
    status = engine.run("enrich", Probe("acme.a"), lambda: ("careful",))
    assert (status.status, status.warnings) == ("ok", ("careful",))
