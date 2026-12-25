"""The plugin guide says what the code does.

The example in ``docs/plugins.md`` installs, runs through analyze, and fills
the graph. Every message the guide quotes is the one longpole gives, and so
is the message for a mask that names the core, which the README quotes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

import pytest

from longpole.cli import main
from longpole.errors import PluginError
from longpole.graph import GraphContext
from longpole.graphtypes import Reason
from longpole.plugins import engine
from longpole.plugins.api import EnrichHook
from longpole.report import read_report
from longpole.store import Store
from tests.support.captures import sample_pass
from tests.support.plugins import Probe, install_plugin
from tests.support.runs import analysed, command, run_of, target
from tests.support.text import normalize

DOCS = Path(__file__).parent.parent / "docs"
GUIDE = DOCS / "plugins.md"
README = DOCS.parent / "README.md"
SELECTION = "--plugins=acme.slow"


def _quoted(message: str, page: Path = GUIDE) -> str:
    """The message normalized, after checking that the page, the guide by default, quotes it.

    The page is wrapped Markdown, so a quote may break over two lines of the file.
    """
    message = normalize(message)
    assert message in normalize(page.read_text(encoding="utf-8")), f"{page.name} lacks: {message}"
    return message


def _example() -> str:
    """The one Python block under "A complete example"; the heading anchors the search."""
    text = GUIDE.read_text(encoding="utf-8")
    _, found, after = text.partition("## A complete example\n")
    assert found, "docs/plugins.md has no section 'A complete example'"
    section = re.split(r"^## ", after, maxsplit=1, flags=re.MULTILINE)[0]
    blocks = re.findall(r"^```python\n(.*?)^```", section, flags=re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1, f"expected one python block, found {len(blocks)}"
    return blocks[0]


def _store(tmp_path: Path) -> Store:
    """A store with the sample pass: three compiles of 24 ms each."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build")
    return store


def test_the_guides_example_runs_through_analyze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plugin of the guide warns of each compile over the limit and writes no section."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    store = _store(tmp_path)
    assert main(["analyze", "--store", str(store.root), SELECTION]) == 0
    capsys.readouterr()

    report = read_report(store.report_path(store.find_build()))
    [status] = report.plugins
    assert (status.id, status.status) == ("acme.slow", "ok")
    a, b, c = (normalize(w) for w in status.warnings)
    assert a == "compile:a::@1:build:gen_a.c took 24 ms"
    assert b == "compile:b::@1:build:gen_b.c took 24 ms"
    assert c == "compile:c::@1:build:gen_c.c took 24 ms"
    assert not [section for section in report.sections if not section.startswith("core.")]


def test_the_guides_example_writes_ext_and_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every compile gets its time in ext; only the one over the limit gets a note."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    [plugin] = [p for p in engine.select("acme.slow") if p.id == "acme.slow"]
    run = run_of(
        command("build:1", "compile", duration=30, target="a", source="a.c", outputs=("a.o",)),
        command("build:2", "compile", duration=5, target="a", source="b.c", outputs=("b.o",)),
        targets=[target("a::@1", "a")],
    )
    result = analysed(run, cast("EnrichHook", plugin))
    compiles = {e.node.id: e for e in result.graph.nodes if e.node.id.startswith("compile:")}
    assert {i: (e.node.note, e.ext) for i, e in compiles.items()} == {
        "compile:a::@1:source:a.c": ("over 20 ms", {"acme.slow": {"ms": 30}}),
        "compile:a::@1:source:b.c": (None, {"acme.slow": {"ms": 5}}),
    }


def test_a_section_the_report_lacks_fails_the_exporter_with_the_guides_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report without core.timeline, and export cannot draw the Perfetto trace."""
    store = _store(tmp_path)
    base = ["--store", str(store.root)]
    assert main(["analyze", *base]) == 0
    capsys.readouterr()
    path = store.report_path(store.find_build())
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["sections"]["core.timeline"]
    path.write_text(json.dumps(document), encoding="utf-8")
    trace = tmp_path / "trace.json"
    assert main(["export", *base, "--perfetto", str(trace)]) == 1
    message = (
        "core.perfetto failed in export: "
        "PluginError: the report has no core.timeline section in a known version"
    )
    assert f"ERROR: {_quoted(message)}" in normalize(capsys.readouterr().err)


def test_a_mask_that_names_the_core_is_refused_with_the_readmes_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``core.*`` chooses nothing outside the core, so analyze stops before it reads the store."""
    store = _store(tmp_path)
    assert main(["analyze", "--store", str(store.root), "--plugins", "core.*,clang"]) == 1
    message = (
        "--plugins 'core.*,clang': mask 'core.*' matches only built-in ids (core, core.*), "
        "which are always on; --plugins chooses only plugins outside the core"
    )
    assert f"ERROR: {_quoted(message, README)}" in normalize(capsys.readouterr().err)


def test_a_wait_from_a_plugin_is_refused_with_the_guides_message() -> None:
    """The schedule derives the waits, so the context refuses a waited_for edge."""
    refused: list[str] = []

    def body(ctx: GraphContext) -> None:
        [link] = [n.id for n in ctx.nodes("action") if n.id.startswith("link:")]
        reason = Reason(text="guessed", facts=("command:build:1",))
        try:
            ctx.add_edge("waited_for", link, link, origin="modeled", reason=reason)
        except PluginError as exc:
            refused.append(str(exc))

    run = run_of(
        command("build:1", "link", target="a", outputs=("a",)),
        targets=[target("a::@1", "a")],
    )
    analysed(run, Probe("acme.slow", body))
    assert [normalize(m) for m in refused] == [
        _quoted(
            "plugin acme.slow added a waited_for edge; "
            "the schedule derives the waits after the plugins"
        )
    ]
