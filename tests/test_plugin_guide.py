"""The example in ``docs/plugins.md`` installs, runs through every stage and draws its section."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.store import Store
from tests.support.plugins import install_plugin
from tests.support.runs import command, run_of, target

GUIDE = Path(__file__).parent.parent / "docs" / "plugins.md"
RUN_ID = "20261217T101500.123Z-a1b2c3"
SELECTION = "--plugins=core.*,acme.slow"


def _example() -> str:
    """The one Python block under "A complete example"; the heading anchors the search."""
    text = GUIDE.read_text(encoding="utf-8")
    _, found, after = text.partition("## A complete example\n")
    assert found, "docs/plugins.md has no section 'A complete example'"
    section = re.split(r"^## ", after, maxsplit=1, flags=re.MULTILINE)[0]
    blocks = re.findall(r"^```python\n(.*?)^```", section, flags=re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1, f"expected one python block, found {len(blocks)}"
    return blocks[0]


def _store(root: Path) -> None:
    Store(root).write_run(
        run_of(
            command("build:1", "compile", duration=40, target="a", source="a.c", outputs=("a.o",)),
            command(
                "build:2",
                "compile",
                start=10,
                duration=70,
                target="a",
                source="b.c",
                outputs=("b.o",),
            ),
            command("build:3", "link", start=90, target="a", outputs=("liba.a",)),
            targets=[target("a::@1", "a")],
        )
    )


def test_the_guides_example_runs_through_enrich_analyze_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plugin of the guide adds ext, writes a version 1 section and draws it twice."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    store = tmp_path / "store"
    _store(store)
    base = ["--store", str(store)]
    for stage in ("enrich", "analyze"):
        assert main([stage, *base, SELECTION]) == 0
    capsys.readouterr()

    report = json.loads((store / "runs" / RUN_ID / "report.json").read_text(encoding="utf-8"))
    section = report["sections"]["acme.slow"]
    assert section["version"] == 1
    assert [(c["action"], c["ms"]) for c in section["data"]["compiles"]] == [
        ("compile:a::@1:source:b.c", 70),
        ("compile:a::@1:source:a.c", 40),
    ]

    assert main(["export", *base, SELECTION]) == 0
    assert "Slowest compiles (acme.slow)" in capsys.readouterr().out
    assert main(["export", *base, SELECTION, "--markdown", "-"]) == 0
    assert "70 ms  compile:a::@1:source:b.c" in capsys.readouterr().out


def test_export_with_only_the_plugin_skips_it_as_the_guide_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The requirement has no record in the report, so the guide tells the reader to add core.*."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.slow", source=_example())
    store = tmp_path / "store"
    _store(store)
    base = ["--store", str(store)]
    for stage in ("enrich", "analyze"):
        assert main([stage, *base, SELECTION]) == 0
    capsys.readouterr()

    assert main(["export", *base, "--plugins=acme.slow"]) == 1
    assert "needs core.actions, which has no record" in capsys.readouterr().err


def test_a_missing_requirement_is_refused_with_the_guides_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The message quoted in the guide is the one analyze prints."""
    _store(tmp_path)
    assert main(["enrich", "--store", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(["analyze", "--store", str(tmp_path), "--plugins=core.*,-core.schedule"]) == 1
    quoted = (
        "plugin core.critical_path requires core.schedule, "
        "which is installed but not selected; select it in --plugins"
    )
    assert quoted in GUIDE.read_text(encoding="utf-8")
    assert quoted in capsys.readouterr().err
