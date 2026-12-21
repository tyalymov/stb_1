"""The engine orders plugins by the data they read and write, and refuses a selection it cannot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import pytest

from longpole.errors import PluginError
from longpole.plugins import engine
from longpole.plugins.api import (
    ANALYZE,
    ENRICH,
    AnalyzeContext,
    AnalyzeHook,
    EnrichContext,
    EnrichHook,
    ExportContext,
    Plugin,
)


@dataclass
class Fake:
    """A plugin with the analyze hook and the declarations of the test."""

    id: str
    reads: Any = ()
    writes: Any = ()
    version: str = "1"
    api_version: int = 1

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Do nothing; only the order is tested here."""
        del ctx
        return ()


@dataclass
class Builder:
    """A plugin with the enrich hook only, which declares as well."""

    id: str
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        """Do nothing."""
        del ctx
        return ()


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
    plugins = [Fake("acme.a", reads=("acme.z.n",)), Fake("acme.z", writes=("acme.z.n",))]
    assert _ids(plugins) == ["acme.z", "acme.a"]


def test_every_writer_of_a_type_runs_before_every_reader_and_ties_go_by_id() -> None:
    """Two writers of ``file`` come before both readers; the free plugins go by id."""
    plugins = [
        Fake("acme.m", reads=("file",), writes=("section:acme.m",)),
        Fake("acme.b", reads=("file",), writes=("section:acme.b",)),
        Builder("acme.z", writes=("file",)),
        Builder("acme.c", writes=("file",)),
        Fake("acme.free", writes=("section:acme.free",)),
    ]
    assert _ids(plugins) == ["acme.c", "acme.free", "acme.z", "acme.b", "acme.m"]


def test_a_plugin_may_read_what_it_writes_without_a_cycle() -> None:
    """A self-read only puts the plugin after the other writers of the type."""
    plugins = [
        Fake("acme.a", reads=("reads",), writes=("reads",)),
        Fake("acme.b", writes=("reads",)),
    ]
    assert _ids(plugins) == ["acme.b", "acme.a"]


def test_a_cycle_of_two_is_named_with_the_types() -> None:
    """Each link says which type the writer hands to the reader."""
    plugins = [
        Fake("acme.a", reads=("acme.b.y",), writes=("acme.a.x",)),
        Fake("acme.b", reads=("acme.a.x",), writes=("acme.b.y",)),
        Fake("acme.c", reads=("acme.a.x",)),
    ]
    assert _refused(plugins) == (
        "plugins read each other's data in a cycle: "
        "acme.a writes acme.a.x, which acme.b reads; acme.b writes acme.b.y, which acme.a reads"
    )


def test_a_cycle_of_three_is_named_and_the_plugins_that_wait_on_it_are_not() -> None:
    """Only the members of the cycle appear, from writer to reader."""
    plugins = [
        Fake("acme.a", reads=("acme.c.z",), writes=("acme.a.x",)),
        Fake("acme.b", reads=("acme.a.x",), writes=("acme.b.y",)),
        Fake("acme.c", reads=("acme.b.y",), writes=("acme.c.z",)),
        Fake("acme.d", reads=("acme.c.z",)),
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
        Builder("acme.a", reads=("file",), writes=("target",)),
        Builder("acme.b", reads=("target",), writes=("file",)),
    ]
    assert _refused(plugins) == (
        "plugins read each other's data in a cycle: "
        "acme.a writes target, which acme.b reads; acme.b writes file, which acme.a reads"
    )


def test_a_type_no_selected_plugin_writes_is_refused_by_reader_then_type() -> None:
    """The first reader by id and its first unwritten type by name are named."""
    plugins = [
        Fake("acme.z", reads=("waited_for",)),
        Fake("acme.b", reads=("writes", "section:core.summary")),
    ]
    assert _refused(plugins) == (
        'plugin acme.b reads "section:core.summary", which no selected plugin writes'
    )


@pytest.mark.parametrize(
    ("plugin", "message"),
    [
        (Fake("acme.x", reads=["action"]), "plugin acme.x has no reads tuple of strings"),
        (Fake("acme.x", writes=("file", 3)), "plugin acme.x has no writes tuple of strings"),
        (
            Fake("acme.x", reads=("actions",)),
            'plugin acme.x: reads holds "actions", which is not a data type',
        ),
        (
            Fake("acme.x", reads=("section:Bad",)),
            'plugin acme.x: reads holds "section:Bad", which is not a data type',
        ),
        (
            Fake("acme.x", writes=("blob:acme.x",)),
            'plugin acme.x: writes holds "blob:acme.x", which is not a data type',
        ),
        (Undeclared("acme.x"), "plugin acme.x has no reads tuple of strings"),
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
    assert _refused([Fake("acme.x", writes=(written,))]) == (
        f'plugin acme.x declares writes "{written}"; a plugin writes core types and '
        "its own acme.x.*, section:acme.x and ext:acme.x only"
    )


def test_a_plugin_may_write_core_types_and_its_own() -> None:
    """Everything the rule allows passes."""
    own = ("action", "waited_for", "acme.x.thing", "section:acme.x", "ext:acme.x")
    assert _ids([Fake("acme.x", reads=own, writes=own)]) == ["acme.x"]


def test_an_enrich_plugin_must_declare_too() -> None:
    """Both hooks that touch the graph or the report need the declarations."""

    class Forgetful:
        id = "acme.x"
        version = "1"
        api_version = 1
        reads = ()

        def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
            del ctx
            return ()

    assert _refused([Forgetful()]) == "plugin acme.x has no writes tuple of strings"


def test_an_exporter_declares_nothing_and_goes_by_id() -> None:
    """A plugin without enrich or analyze has no place in the data, only an id."""
    plugins = [
        Exporter("acme.draw"),
        Fake("acme.b", reads=("acme.c.x",)),
        Fake("acme.c", writes=("acme.c.x",)),
    ]
    assert _ids(plugins) == ["acme.c", "acme.b", "acme.draw"]


def test_two_plugins_with_one_id_are_refused_by_name() -> None:
    """A duplicate id is a clear error, not a crash in the cycle finder."""
    assert _refused([Fake("acme.a"), Fake("acme.b"), Fake("acme.a")]) == (
        "plugin id acme.a is given more than once"
    )


def test_the_built_ins_and_clang_run_in_the_order_of_their_data() -> None:
    """The graph builders first, each after the writers of what it reads, then the sections."""
    chosen = engine.order(engine.select("core.*,clang", ENRICH, ANALYZE))
    assert [p.id for p in chosen if isinstance(p, EnrichHook | AnalyzeHook)] == [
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
    status = engine.run("analyze", Fake("acme.a"), lambda: cast(Any, None))
    assert (status.status, status.message) == (
        "failed",
        "TypeError: analyze hook returned NoneType, not a tuple of warnings",
    )


def test_a_plugin_that_exits_has_failed_too() -> None:
    """SystemExit from plugin code must not end the command."""

    def leave() -> tuple[str, ...]:
        raise SystemExit(3)

    status = engine.run("analyze", Fake("acme.a"), leave)
    assert (status.status, status.message) == ("failed", "SystemExit: 3")


def test_warnings_are_kept_and_a_skip_has_its_reason() -> None:
    """``run`` keeps what the hook returned; ``skipped`` takes no time."""
    status = engine.run("analyze", Fake("acme.a"), lambda: ("careful",))
    assert (status.status, status.warnings) == ("ok", ("careful",))
    status = engine.skipped("analyze", Fake("acme.a"), "needs it")
    assert (status.status, status.message, status.elapsed_ms) == ("skipped", "needs it", 0)
