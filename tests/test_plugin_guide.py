"""The plugin guide says what the code does.

The example in ``docs/plugins.md`` installs, runs through ``report``, and
writes its ``ext`` and notes. Every message the guide quotes is the one
longpole gives, and so is the message for a mask that names the core, which
the README quotes.
"""

from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path
from typing import cast

import pytest

from longpole import database
from longpole.cli import main
from longpole.database import Value
from longpole.errors import PluginError
from longpole.pipeline import write_report
from longpole.plugins import engine
from longpole.plugins.api import EnrichContext, EnrichHook, Reason
from longpole.store import Store
from tests.support.captures import sample_pass
from tests.support.database import with_sessions
from tests.support.plugins import Probe, install_plugin
from tests.support.runs import command, run_of, target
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


def _one(path: Path, sql: str) -> tuple[Value, ...]:
    """The one row a query on the report at ``path`` gives."""
    with closing(database.open_read_only(path)) as conn:
        (row,) = database.read(conn, sql).rows
    return row


def _store(tmp_path: Path) -> Store:
    """A store with the sample pass: three compiles of 24 ms each."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build")
    return store


def test_the_guides_example_runs_through_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plugin of the guide warns of each compile over the limit, in the report too."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    assert main(["report", str(store.root), SELECTION, "--output", str(path)]) == 0
    capsys.readouterr()
    assert _one(path, "SELECT name, status FROM plugins") == ("acme.slow", "ok")
    assert _one(path, "SELECT group_concat(text, '; ') FROM warnings WHERE source = 'plugin'") == (
        "compile:a::@1:build:gen_a.c took 24 ms; "
        "compile:b::@1:build:gen_b.c took 24 ms; "
        "compile:c::@1:build:gen_c.c took 24 ms",
    )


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
    path = tmp_path / "report.db"
    write_report(with_sessions(run), [cast("EnrichHook", plugin)], path)
    assert _one(
        path,
        "SELECT group_concat(n.key || ' ' || COALESCE(n.note, '-') || ' ' || x.data, '; ')"
        " FROM nodes n JOIN ext x ON x.node_id = n.id",
    ) == ('compile:a::@1:source:a.c over 20 ms {"ms": 30}; compile:a::@1:source:b.c - {"ms": 5}',)


def test_a_mask_that_names_the_core_is_refused_with_the_readmes_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``core.*`` chooses nothing outside the core, so report stops before it reads the store."""
    store = _store(tmp_path)
    assert main(["report", str(store.root), "--plugins", "core.*,clang"]) == 1
    message = (
        "--plugins 'core.*,clang': mask 'core.*' matches only built-in ids (core, core.*), "
        "which are always on; --plugins chooses only plugins outside the core"
    )
    assert f"ERROR: {_quoted(message, README)}" in normalize(capsys.readouterr().err)


def test_a_wait_from_a_plugin_is_refused_with_the_guides_message(tmp_path: Path) -> None:
    """The schedule derives the waits, so the context refuses a waited_for edge."""
    refused: list[str] = []

    def body(ctx: EnrichContext) -> None:
        [(link,)] = ctx.rows("SELECT id FROM nodes WHERE key = 'link:a::@1'")
        reason = Reason(text="guessed", facts=("command:build:1",))
        try:
            ctx.add_edge("waited_for", int(str(link)), 2, origin="modeled", reason=reason)
        except PluginError as exc:
            refused.append(str(exc))

    run = run_of(
        command("build:1", "link", target="a", outputs=("a",)),
        command("build:2", "compile", target="a", source="a.c", outputs=("a.o",)),
        targets=[target("a::@1", "a")],
    )
    write_report(with_sessions(run), [Probe("acme.slow", body)], tmp_path / "report.db")
    assert [normalize(m) for m in refused] == [
        _quoted(
            "plugin acme.slow: add_edge('waited_for', 1, 2) was refused: "
            "the schedule derives the waits after the plugins"
        )
    ]
