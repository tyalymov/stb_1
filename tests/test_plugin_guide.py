"""The example in ``docs/plugins.md`` installs, runs through analyze and export, and draws."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.store import Store
from tests.support.captures import sample_pass
from tests.support.plugins import install_plugin

GUIDE = Path(__file__).parent.parent / "docs" / "plugins.md"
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


def test_a_missing_requirement_in_the_command_is_refused_with_the_guides_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The message quoted in the guide is the one analyze prints."""
    store = _store(tmp_path)
    assert main(["analyze", "--store", str(store.root), "--plugins=core.*,-core.files"]) == 1
    quoted = (
        "plugin core.custom requires core.files, "
        "which is installed but not selected; select it in --plugins"
    )
    assert quoted in GUIDE.read_text(encoding="utf-8")
    assert quoted in capsys.readouterr().err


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
    quoted = (
        "core.perfetto failed in export: "
        "PluginError: the report has no core.timeline section in a known version"
    )
    assert quoted in GUIDE.read_text(encoding="utf-8")
    assert quoted in capsys.readouterr().err
