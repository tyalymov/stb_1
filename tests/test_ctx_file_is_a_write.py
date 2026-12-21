"""ctx.file() makes a file node, so it is a write of ``file``: declared, checked, ordered."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from longpole.errors import PluginError
from longpole.plugins import engine
from longpole.plugins.api import ANALYZE, AnalyzeContext, AnalyzeHook
from tests.support.runs import analysed, build_file, run_of, source_file

SRC = source_file("a.c")


@dataclass
class _Plugin:
    """A plugin whose analyze hook is a function of the test."""

    id: str
    body: Callable[[AnalyzeContext], None]
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    version: str = "1"
    api_version: int = 1

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Run the test's body."""
        self.body(ctx)
        return ()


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
        _Plugin("acme.maker", _maker("b.o"), writes=("file",)),
        _Plugin("acme.sneak", sneak, reads=("file",), writes=("section:acme.sneak",)),
    )
    assert seen == ["file:build:b.o"]
    [_, status] = result.report.plugins
    assert status.status == "failed"
    assert status.message == (
        'PluginError: plugin acme.sneak writes "file", which is not in its writes'
    )
    assert result.report.sections == {}


def test_a_reader_of_file_runs_after_every_plugin_that_creates_files() -> None:
    """By id the reader would run between the makers; ``file`` in their writes puts it last.

    The built-in plugins are held to the same rule: every core reader of
    ``file`` runs after every core plugin that declares it writes ``file``.
    """

    def lists_files(ctx: AnalyzeContext) -> None:
        ctx.set_section([node.id for node in ctx.nodes("file")], version=1)

    plugins = (
        _Plugin("acme.m", lists_files, reads=("file",), writes=("section:acme.m",)),
        _Plugin("acme.z", _maker("z.o"), writes=("file",)),
        _Plugin("acme.a", _maker("a.o"), writes=("file",)),
    )
    assert [plugin.id for plugin in engine.order(plugins)] == ["acme.a", "acme.z", "acme.m"]
    report = analysed(run_of(), *plugins).report
    assert [s.status for s in report.plugins] == ["ok", "ok", "ok"]
    assert report.sections["acme.m"].data == ["file:build:a.o", "file:build:z.o"]

    core = [p for p in engine.order(engine.select("core.*", ANALYZE)) if isinstance(p, AnalyzeHook)]
    makers = [i for i, plugin in enumerate(core) if "file" in plugin.writes]
    readers = [i for i, plugin in enumerate(core) if "file" in plugin.reads]
    assert {core[i].id for i in makers} == {"core.files", "core.link_inputs", "core.tests"}
    assert {core[i].id for i in readers} == {"core.schedule", "core.sizes"}
    assert min(readers) > max(makers)
