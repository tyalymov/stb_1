"""The engine orders plugins by the data they read and write, and refuses a selection it cannot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import pytest

from longpole.errors import PluginError
from longpole.plugins import engine
from longpole.plugins.api import AnalyzeContext, ExportContext, Plugin
from tests.support.plugins import Probe


@dataclass
class Undeclared:
    """A plugin with the analyze hook that forgot its declarations."""

    id: str
    version: str = "1"
    api_version: int = 1

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Do nothing."""
        del ctx
        return ()


@dataclass
class Exporter:
    """A plugin with the export hook only; it declares nothing."""

    id: str
    version: str = "1"
    api_version: int = 1

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Do nothing."""
        del ctx
        return ()


def _ids(plugins: list[Any]) -> list[str]:
    """The ids in the order the engine gives."""
    return [plugin.id for plugin in engine.order(cast("list[Plugin]", plugins))]


def _refused(plugins: list[Any]) -> str:
    """The message the engine refuses the selection with."""
    with pytest.raises(PluginError) as caught:
        engine.order(cast("list[Plugin]", plugins))
    return str(caught.value)


def test_a_writer_runs_before_its_reader_even_against_id_order() -> None:
    """The reader sorts first by id and still waits for the writer."""
    plugins = [Probe("acme.a", reads=("acme.z.n",)), Probe("acme.z", writes=("acme.z.n",))]
    assert _ids(plugins) == ["acme.z", "acme.a"]


def test_every_writer_of_a_type_runs_before_every_reader_and_ties_go_by_id() -> None:
    """Two writers of ``file`` come before both readers; the free plugins go by id."""
    plugins = [
        Probe("acme.m", reads=("file",), writes=("section:acme.m",)),
        Probe("acme.b", reads=("file",), writes=("section:acme.b",)),
        Probe("acme.z", writes=("file",)),
        Probe("acme.c", writes=("file",)),
        Probe("acme.free", writes=("section:acme.free",)),
    ]
    assert _ids(plugins) == ["acme.c", "acme.free", "acme.z", "acme.b", "acme.m"]


def test_a_plugin_may_read_what_it_writes_without_a_cycle() -> None:
    """A self-read only puts the plugin after the other writers of the type."""
    plugins = [
        Probe("acme.a", reads=("reads",), writes=("reads",)),
        Probe("acme.b", writes=("reads",)),
    ]
    assert _ids(plugins) == ["acme.b", "acme.a"]


def test_a_cycle_of_two_is_named_with_the_types() -> None:
    """Each link says which type the writer hands to the reader."""
    plugins = [
        Probe("acme.a", reads=("acme.b.y",), writes=("acme.a.x",)),
        Probe("acme.b", reads=("acme.a.x",), writes=("acme.b.y",)),
        Probe("acme.c", reads=("acme.a.x",)),
    ]
    assert _refused(plugins) == (
        "plugins read each other's data in a cycle: "
        "acme.a writes acme.a.x, which acme.b reads; acme.b writes acme.b.y, which acme.a reads"
    )


def test_a_cycle_of_three_is_named_and_the_plugins_that_wait_on_it_are_not() -> None:
    """Only the members of the cycle appear, from writer to reader."""
    plugins = [
        Probe("acme.a", reads=("acme.c.z",), writes=("acme.a.x",)),
        Probe("acme.b", reads=("acme.a.x",), writes=("acme.b.y",)),
        Probe("acme.c", reads=("acme.b.y",), writes=("acme.c.z",)),
        Probe("acme.d", reads=("acme.c.z",)),
    ]
    assert _refused(plugins) == (
        "plugins read each other's data in a cycle: "
        "acme.a writes acme.a.x, which acme.b reads; "
        "acme.b writes acme.b.y, which acme.c reads; "
        "acme.c writes acme.c.z, which acme.a reads"
    )


def test_a_cycle_through_core_types_is_refused_too() -> None:
    """Core types are shared, so two plugins can tie each other through them."""
    plugins = [
        Probe("acme.a", reads=("file",), writes=("target",)),
        Probe("acme.b", reads=("target",), writes=("file",)),
    ]
    assert _refused(plugins) == (
        "plugins read each other's data in a cycle: "
        "acme.a writes target, which acme.b reads; acme.b writes file, which acme.a reads"
    )


def test_a_type_no_selected_plugin_writes_is_refused_by_reader_then_type() -> None:
    """The first reader by id and its first unwritten type by name are named."""
    plugins = [
        Probe("acme.z", reads=("waited_for",)),
        Probe("acme.b", reads=("writes", "section:core.summary")),
    ]
    assert _refused(plugins) == (
        'plugin acme.b reads "section:core.summary", which no selected plugin writes'
    )


@pytest.mark.parametrize(
    ("plugin", "message"),
    [
        (Probe("acme.x", reads=["action"]), "plugin acme.x has no reads tuple of strings"),
        (Probe("acme.x", writes=("file", 3)), "plugin acme.x has no writes tuple of strings"),
        (
            Probe("acme.x", reads=("actions",)),
            'plugin acme.x: reads holds "actions", which is not a data type',
        ),
        (
            Probe("acme.x", reads=("section:Bad",)),
            'plugin acme.x: reads holds "section:Bad", which is not a data type',
        ),
        (
            Probe("acme.x", writes=("blob:acme.x",)),
            'plugin acme.x: writes holds "blob:acme.x", which is not a data type',
        ),
        (Undeclared("acme.x"), "plugin acme.x has no reads tuple of strings"),
        (Probe("acme.x", writes=None), "plugin acme.x has no writes tuple of strings"),
    ],
)
def test_malformed_declarations_are_refused(plugin: Any, message: str) -> None:
    """A list, an item that is not a string or not a data type, or nothing at all."""
    assert _refused([plugin]) == message


@pytest.mark.parametrize(
    "written",
    ["section:core.summary", "ext:clang", "clang.header", "acme.xy.t"],
)
def test_a_plugin_may_not_write_what_belongs_to_another(written: str) -> None:
    """Core types and its own types, section and ext only."""
    assert _refused([Probe("acme.x", writes=(written,))]) == (
        f'plugin acme.x declares writes "{written}"; a plugin writes core types and '
        "its own acme.x.*, section:acme.x and ext:acme.x only"
    )


def test_a_type_belongs_to_the_longest_selected_id_it_starts_with() -> None:
    """With ``acme.b`` selected, ``acme.b.t`` is its type, though it starts with ``acme.`` too."""
    assert _refused([Probe("acme", writes=("acme.b.t",)), Probe("acme.b")]) == (
        'plugin acme declares writes "acme.b.t", which belongs to plugin acme.b'
    )
    assert _ids([Probe("acme", writes=("acme.b.t",)), Probe("acme.c")]) == ["acme", "acme.c"]


def test_a_plugin_may_write_core_types_and_its_own() -> None:
    """Everything the rule allows passes."""
    own = ("action", "waited_for", "acme.x.thing", "section:acme.x", "ext:acme.x")
    assert _ids([Probe("acme.x", reads=own, writes=own)]) == ["acme.x"]


def test_plugins_that_share_an_id_are_refused_by_name() -> None:
    """A duplicate id is a clear error, not a crash in the cycle finder; an exporter counts too."""
    assert _refused([Probe("acme.a"), Probe("acme.b"), Probe("acme.a")]) == (
        "plugin ids must be unique; given more than once: acme.a"
    )
    assert _refused([Exporter("acme.b"), Probe("acme.a"), Probe("acme.b"), Probe("acme.a")]) == (
        "plugin ids must be unique; given more than once: acme.a, acme.b"
    )


def test_the_built_ins_and_clang_run_in_the_order_of_their_data() -> None:
    """The graph builders first, each after the writers of what it reads, then the sections."""
    assert [p.id for p in engine.order(engine.select("core.*,clang", "analyze"))] == [
        "core.actions",
        "clang",
        "core.custom",
        "core.files",
        "core.tests",
        "core.link_inputs",
        "core.schedule",
        "core.critical_path",
        "core.sizes",
        "core.summary",
        "core.timeline",
        "core.utilization",
    ]


def test_a_hook_that_returns_no_warnings_tuple_has_failed() -> None:
    """A plugin returning None is a failure with a message, not a crash later on."""
    status = engine.run("analyze", Probe("acme.a"), lambda: cast(Any, None))
    assert (status.status, status.message) == (
        "failed",
        "TypeError: analyze hook returned NoneType, not a tuple of warnings",
    )


def test_a_plugin_that_exits_has_failed_too() -> None:
    """SystemExit from plugin code must not end the command."""

    def leave() -> tuple[str, ...]:
        raise SystemExit(3)

    status = engine.run("analyze", Probe("acme.a"), leave)
    assert (status.status, status.message) == ("failed", "SystemExit: 3")


def test_warnings_are_kept_and_a_skip_has_its_reason() -> None:
    """``run`` keeps what the hook returned; ``skipped`` takes no time."""
    status = engine.run("analyze", Probe("acme.a"), lambda: ("careful",))
    assert (status.status, status.warnings) == ("ok", ("careful",))
    status = engine.skipped(Probe("acme.a"), "needs it")
    assert (status.status, status.message, status.elapsed_ms) == ("skipped", "needs it", 0)
