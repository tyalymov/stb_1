"""The plugin guide and the core plugins table say what the code does.

The example in ``docs/plugins.md`` installs, runs through analyze and export,
and draws. Every message the guide quotes is the one longpole gives. The
reads and writes in the table of ``docs/graph.md`` are the plugins' own.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

import pytest

from longpole.cli import main
from longpole.core.analysis import schedule as core_schedule
from longpole.errors import PluginError
from longpole.plugins import engine
from longpole.plugins.api import AnalyzeContext, Plugin
from longpole.store import Store
from tests.support.captures import sample_pass
from tests.support.plugins import Probe, install_plugin
from tests.support.runs import analysed, plugin_statuses, run_of

DOCS = Path(__file__).parent.parent / "docs"
GUIDE = DOCS / "plugins.md"
SELECTION = "--plugins=core.*,acme.slow"


def _read_files(ctx: AnalyzeContext) -> None:
    """A hook body that reads the file nodes."""
    ctx.nodes("file")


def _fail(ctx: object) -> tuple[str, ...]:
    """A hook body, or a whole hook, that fails."""
    del ctx
    raise RuntimeError("broken")


def _quoted(message: str) -> str:
    """The message, after checking that the guide quotes it."""
    assert message in GUIDE.read_text(encoding="utf-8"), f"docs/plugins.md lacks: {message}"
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


def test_the_guides_example_runs_through_analyze_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plugin of the guide adds ext, writes a version 1 section and draws it twice."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    store = _store(tmp_path)
    base = ["--store", str(store.root)]
    assert main(["analyze", *base, SELECTION]) == 0
    capsys.readouterr()

    path = store.report_path(store.find_build())
    section = json.loads(path.read_text(encoding="utf-8"))["sections"]["acme.slow"]
    assert section["version"] == 1
    assert [(c["action"], c["ms"]) for c in section["data"]["compiles"]] == [
        ("compile:a::@1:build:gen_a.c", 24),
        ("compile:b::@1:build:gen_b.c", 24),
        ("compile:c::@1:build:gen_c.c", 24),
    ]

    assert main(["export", *base, SELECTION]) == 0
    assert "Slowest compiles (acme.slow)" in capsys.readouterr().out
    assert main(["export", *base, SELECTION, "--markdown", "-"]) == 0
    assert "24 ms  compile:a::@1:build:gen_a.c" in capsys.readouterr().out


def test_export_with_only_the_plugin_draws_its_section_as_the_guide_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Export needs only the report, so the plugin alone is enough."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    store = _store(tmp_path)
    base = ["--store", str(store.root)]
    assert main(["analyze", *base, SELECTION]) == 0
    capsys.readouterr()

    assert main(["export", *base, "--plugins=acme.slow"]) == 0
    out = capsys.readouterr().out
    assert "Slowest compiles (acme.slow)" in out
    assert "critical path" not in out


def test_a_read_without_a_selected_writer_is_refused_with_the_guides_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The message quoted in the guide is the one analyze prints."""
    store = _store(tmp_path)
    assert main(["analyze", "--store", str(store.root), "--plugins=core.*,-core.schedule"]) == 1
    message = 'plugin core.critical_path reads "waited_for", which no selected plugin writes'
    assert f"ERROR: {_quoted(message)}\n" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("plugins", "message"),
    [
        (
            [Probe("acme.slow"), Probe("acme.slow")],
            "plugin ids must be unique; given more than once: acme.slow",
        ),
        (
            [Probe("acme.slow", reads=["action"])],
            "plugin acme.slow has no reads tuple of strings",
        ),
        (
            [Probe("acme.slow", reads=("actions",))],
            'plugin acme.slow: reads holds "actions", which is not a data type',
        ),
        (
            [Probe("acme.slow", writes=("section:core.summary",))],
            'plugin acme.slow declares writes "section:core.summary"; a plugin writes core types '
            "and its own acme.slow.*, section:acme.slow and ext:acme.slow only",
        ),
        (
            [Probe("acme", writes=("acme.b.t",)), Probe("acme.b")],
            'plugin acme declares writes "acme.b.t", which belongs to plugin acme.b',
        ),
        (
            [
                Probe("acme.a", reads=("acme.b.y",), writes=("acme.a.x",)),
                Probe("acme.b", reads=("acme.a.x",), writes=("acme.b.y",)),
            ],
            "plugins read each other's data in a cycle: acme.a writes acme.a.x, "
            "which acme.b reads; acme.b writes acme.b.y, which acme.a reads",
        ),
    ],
)
def test_declarations_are_refused_with_the_guides_messages(
    plugins: list[Probe], message: str
) -> None:
    """Each refusal of the declarations the guide quotes, as the engine words it."""
    with pytest.raises(PluginError) as caught:
        engine.order(cast("list[Plugin]", plugins))
    assert str(caught.value) == _quoted(message)


def test_a_plugin_that_reads_file_and_writes_belongs_to_runs_between_graph_and_schedule() -> None:
    """``core.execution_graph`` reads nothing, so a plugin adding core edges to it is no cycle."""
    acme = Probe("acme", reads=("file",), writes=("belongs_to",))
    ordered = [
        p.id for p in engine.order([*engine.select("core.*", "analyze"), cast("Plugin", acme)])
    ]
    assert (
        ordered.index("core.execution_graph")
        < ordered.index("acme")
        < ordered.index("core.schedule")
    )


def test_a_plugin_that_reads_waited_for_and_writes_belongs_to_makes_the_guides_cycle() -> None:
    """With core.* selected, core.schedule closes the cycle the guide quotes."""
    acme = Probe("acme", reads=("waited_for",), writes=("belongs_to",))
    with pytest.raises(PluginError) as caught:
        engine.order([*engine.select("core.*", "analyze"), cast("Plugin", acme)])
    message = (
        "plugins read each other's data in a cycle: acme writes belongs_to, which core.schedule "
        "reads; core.schedule writes waited_for, which acme reads"
    )
    assert str(caught.value) == _quoted(message)


def test_a_plugin_that_reads_a_core_section_and_writes_what_its_writer_reads_is_a_cycle() -> None:
    """The guide's second cycle: core.tests reads ``defined_in`` and writes its section."""
    acme = Probe("acme", reads=("section:core.tests",), writes=("defined_in",))
    with pytest.raises(PluginError) as caught:
        engine.order([*engine.select("core.*", "analyze"), cast("Plugin", acme)])
    assert str(caught.value) == (
        "plugins read each other's data in a cycle: acme writes defined_in, which core.tests "
        "reads; core.tests writes section:core.tests, which acme reads"
    )


def test_a_plugin_that_reads_the_critical_path_and_writes_file_is_a_cycle_of_three() -> None:
    """The guide's first case through a section: core.critical_path reads waited_for."""
    acme = Probe("acme", reads=("section:core.critical_path",), writes=("file",))
    with pytest.raises(PluginError) as caught:
        engine.order([*engine.select("core.*", "analyze"), cast("Plugin", acme)])
    assert str(caught.value) == (
        "plugins read each other's data in a cycle: acme writes file, which core.schedule reads; "
        "core.schedule writes waited_for, which core.critical_path reads; "
        "core.critical_path writes section:core.critical_path, which acme reads"
    )


@pytest.mark.parametrize(
    ("plugin", "message"),
    [
        (
            Probe("acme.slow", writes=("section:acme.slow",), body=_read_files),
            'plugin acme.slow reads "file", which is not in its reads',
        ),
        (
            Probe("acme.slow", writes=("section:acme.slow",)),
            "plugin acme.slow declares section:acme.slow in writes but wrote no section",
        ),
    ],
)
def test_a_plugin_outside_its_declarations_fails_with_the_guides_message(
    plugin: Probe, message: str
) -> None:
    """An undeclared read and a declared section never written fail the plugin, as quoted."""
    (status,) = plugin_statuses(analysed(run_of(), cast("Plugin", plugin)).report)
    assert (status.status, status.message) == ("failed", f"PluginError: {_quoted(message)}")


def test_a_failed_writer_skips_its_readers_with_the_guides_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed core.schedule skips both readers of the waits."""
    monkeypatch.setattr(core_schedule.PLUGIN, "analyze", _fail)
    store = _store(tmp_path)
    assert main(["analyze", "--store", str(store.root)]) == 1
    err = capsys.readouterr().err
    message = _quoted('needs "waited_for" from core.schedule, which failed')
    for reader in ("core.critical_path", "core.timeline"):
        assert f"{reader} skipped: {message}" in err


def test_a_skip_down_the_chain_names_the_root_failure_as_the_guide_says() -> None:
    """acme.c reads only what the skipped acme.b writes, and the message names acme.a."""
    plugins = [
        Probe("acme.a", writes=("acme.a.n",), body=_fail),
        Probe("acme.b", reads=("acme.a.n",), writes=("acme.b.n",)),
        Probe("acme.c", reads=("acme.b.n",)),
    ]
    report = analysed(run_of(), *cast("list[Plugin]", plugins)).report
    status = {s.id: s for s in report.plugins}["acme.c"]
    message = 'needs "acme.b.n" from acme.b, which was skipped because acme.a failed'
    assert (status.status, status.message) == ("skipped", _quoted(message))


def test_a_section_the_report_lacks_fails_the_exporter_with_the_guides_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Analyze without core.timeline, and export cannot draw the Perfetto trace."""
    store = _store(tmp_path)
    base = ["--store", str(store.root)]
    assert main(["analyze", *base, "--plugins=core.*,-core.timeline"]) == 0
    capsys.readouterr()
    trace = tmp_path / "trace.json"
    assert main(["export", *base, "--plugins", "core.perfetto", "--perfetto", str(trace)]) == 1
    message = (
        "core.perfetto failed in export: "
        "PluginError: the report has no core.timeline section in a known version"
    )
    assert f"ERROR: {_quoted(message)}\n" in capsys.readouterr().err


def _core_table() -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """Plugin, reads and writes of each row of the core plugins table in ``docs/graph.md``."""
    text = (DOCS / "graph.md").read_text(encoding="utf-8")
    _, found, after = text.partition("### Core plugins\n")
    assert found, "docs/graph.md has no section 'Core plugins'"
    section = re.split(r"^#", after, maxsplit=1, flags=re.MULTILINE)[0]
    rows = re.findall(r"^\| `([a-z_.]+)` \| ([^|]*) \| ([^|]*) \|", section, flags=re.MULTILINE)
    return [
        (plugin_id, tuple(re.findall(r"`([^`]+)`", reads)), tuple(re.findall(r"`([^`]+)`", writes)))
        for plugin_id, reads, writes in rows
    ]


def test_the_core_plugins_table_has_every_plugins_reads_and_writes_in_run_order() -> None:
    """The table in docs/graph.md cannot drift from the declarations or the order."""
    ordered = engine.order(engine.select("core.*", "analyze"))
    declared = [(p.id, p.reads, p.writes) for p in ordered]
    assert _core_table() == declared
