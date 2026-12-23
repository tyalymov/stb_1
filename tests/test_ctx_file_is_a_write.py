"""ctx.file() makes a file node, so it is a write of ``file``: declared, checked, ordered.

``Probe(id, body, reads=..., writes=...)`` is a plugin whose analyze hook runs ``body``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from longpole.errors import PluginError
from longpole.plugins import engine
from longpole.plugins.api import AnalyzeContext
from tests.support.plugins import Probe
from tests.support.runs import analysed, build_file, plugin_statuses, run_of, source_file

SRC = source_file("a.c")


def _maker(path: str) -> Callable[[AnalyzeContext], None]:
    """A hook that makes the node of one build file."""

    def body(ctx: AnalyzeContext) -> None:
        ctx.file(build_file(path))

    return body


def test_an_undeclared_ctx_file_fails_the_plugin() -> None:
    """The call is refused before a node is made; catching the error does not save the plugin.

    The plugin looks at the file nodes right after the refused call, before
    any rollback: only the node ``acme.maker`` made is there.
    """
    seen: list[str] = []

    def sneak(ctx: AnalyzeContext) -> None:
        with contextlib.suppress(PluginError):
            ctx.file(SRC)
        seen.extend(node.id for node in ctx.nodes("file"))
        ctx.set_section({"made": "nothing"}, version=1)

    result = analysed(
        run_of(),
        Probe("acme.maker", _maker("b.o"), writes=("file",)),
        Probe("acme.sneak", sneak, reads=("file",), writes=("section:acme.sneak",)),
    )
    assert seen == ["file:build:b.o"]
    [_, status] = plugin_statuses(result.report)
    assert status.status == "failed"
    assert status.message == (
        'PluginError: plugin acme.sneak writes "file", which is not in its writes'
    )
    assert "acme.sneak" not in result.report.sections


def test_a_reader_of_file_runs_after_every_plugin_that_creates_files() -> None:
    """By id the reader would run between the makers; ``file`` in their writes puts it last.

    The built-in plugins are held to the same rule: every core reader of
    ``file`` runs after every core plugin that declares it writes ``file``.
    """

    def lists_files(ctx: AnalyzeContext) -> None:
        ctx.set_section([node.id for node in ctx.nodes("file")], version=1)

    plugins = (
        Probe("acme.m", lists_files, reads=("file",), writes=("section:acme.m",)),
        Probe("acme.z", _maker("z.o"), writes=("file",)),
        Probe("acme.a", _maker("a.o"), writes=("file",)),
    )
    assert [plugin.id for plugin in engine.order(plugins)] == ["acme.a", "acme.z", "acme.m"]
    report = analysed(run_of(), *plugins).report
    assert [s.status for s in plugin_statuses(report)] == ["ok", "ok", "ok"]
    assert report.sections["acme.m"].data == ["file:build:a.o", "file:build:z.o"]

    core = engine.order(engine.select("core.*", "analyze"))
    makers = [i for i, plugin in enumerate(core) if "file" in plugin.writes]
    readers = [i for i, plugin in enumerate(core) if "file" in plugin.reads]
    assert {core[i].id for i in makers} == {"core.execution_graph"}
    assert {core[i].id for i in readers} == {"core.schedule", "core.sizes"}
    assert min(readers) > max(makers)
