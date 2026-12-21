"""Plugins come from built-ins and installed packages, and only the chosen ones are imported."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import pytest

from longpole.cli import main
from longpole.errors import PluginError, UsageError
from longpole.plugins import engine, registry
from longpole.plugins.api import ANALYZE, ENRICH
from longpole.store import Store
from tests.support.captures import sample_pass
from tests.support.plugins import install_plugin, plugin_source


def _install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin_id: str, source: str | None = None
) -> str:
    """Install one plugin in its own package and return its module name."""
    return install_plugin(
        tmp_path,
        monkeypatch,
        plugin_id=plugin_id,
        source=plugin_source(plugin_id) if source is None else source,
        dist=f"dist_{plugin_id.replace('.', '_')}",
    )


def _ids(masks: str) -> list[str]:
    return [plugin.id for plugin in engine.select(masks, ENRICH)]


def test_an_installed_plugin_that_is_not_selected_is_never_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken package cannot hurt a run that does not select it."""
    module = _install(tmp_path, monkeypatch, "acme.probe", "raise RuntimeError('imported')\n")
    assert "acme.probe" in registry.available()
    assert _ids("core.*") == [
        "core.actions",
        "core.critical_path",
        "core.custom",
        "core.files",
        "core.link_inputs",
        "core.markdown",
        "core.perfetto",
        "core.schedule",
        "core.sizes",
        "core.summary",
        "core.terminal",
        "core.tests",
        "core.timeline",
        "core.utilization",
    ]
    assert module not in sys.modules


def test_a_selected_plugin_loads_in_id_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default-style mask and an explicit id together give both, ordered by id."""
    _install(tmp_path, monkeypatch, "acme.probe")
    assert _ids("core.*,acme.probe") == [
        "acme.probe",
        "core.actions",
        "core.critical_path",
        "core.custom",
        "core.files",
        "core.link_inputs",
        "core.markdown",
        "core.perfetto",
        "core.schedule",
        "core.sizes",
        "core.summary",
        "core.terminal",
        "core.tests",
        "core.timeline",
        "core.utilization",
    ]
    assert _ids("acme.probe,nothing.like.this") == ["acme.probe"]


def test_an_id_that_differs_from_the_entry_point_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name the user selects by must be the name the plugin writes under."""
    _install(tmp_path, monkeypatch, "acme.one", plugin_source("acme.other"))
    with pytest.raises(PluginError, match=r"acme\.one.*acme\.other"):
        _ids("acme.one")


def test_core_names_and_invalid_names_are_ignored_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A package cannot take a core.* id, or get switched on by core.*."""
    _install(tmp_path, monkeypatch, "core.evil")
    _install(tmp_path, monkeypatch, "Not-Valid")
    with caplog.at_level(logging.WARNING):
        known = registry.available()
    assert "core.actions" in known
    assert "core.evil" not in known
    assert "Not-Valid" not in known
    assert "core.evil" in caplog.text
    assert "Not-Valid" in caplog.text


def test_a_duplicate_id_is_refused_only_when_it_is_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two packages claiming one id do not break runs that leave it out."""
    install_plugin(
        tmp_path / "a",
        monkeypatch,
        plugin_id="acme.probe",
        source=plugin_source("acme.probe"),
        dist="one",
    )
    install_plugin(
        tmp_path / "b",
        monkeypatch,
        plugin_id="acme.probe",
        source=plugin_source("acme.probe"),
        dist="two",
    )
    assert _ids("core.*") == [
        "core.actions",
        "core.critical_path",
        "core.custom",
        "core.files",
        "core.link_inputs",
        "core.markdown",
        "core.perfetto",
        "core.schedule",
        "core.sizes",
        "core.summary",
        "core.terminal",
        "core.tests",
        "core.timeline",
        "core.utilization",
    ]
    with pytest.raises(PluginError, match=r"acme\.probe is provided by several packages"):
        _ids("acme.probe")


def test_a_plugin_for_another_api_version_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message says which API the plugin wants and which one this longpole has."""
    _install(tmp_path, monkeypatch, "acme.probe", plugin_source("acme.probe", api_version=2))
    with pytest.raises(
        PluginError,
        match=r"plugin acme\.probe was written for plugin API 2; this longpole provides API 1",
    ):
        _ids("acme.probe")


def test_a_plugin_that_cannot_be_imported_or_lacks_attributes_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Foreign code failing at load is a refusal that names the plugin."""
    _install(tmp_path, monkeypatch, "acme.broken", "raise RuntimeError('boom')\n")
    _install(tmp_path, monkeypatch, "acme.bare", "class P:\n    id = 'acme.bare'\nPLUGIN = P()\n")
    with pytest.raises(PluginError, match=r"acme\.broken.*cannot be imported.*boom"):
        _ids("acme.broken")
    with pytest.raises(PluginError, match=r"acme\.bare has no integer api_version"):
        _ids("acme.bare")


def test_a_stage_with_no_plugin_that_has_its_hook_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Selecting only plugins for other stages (or none) cannot run enrich."""
    _install(tmp_path, monkeypatch, "acme.later", plugin_source("acme.later", hook=False))
    with pytest.raises(
        UsageError, match=r"selects no enrich plugin; known plugins: .*acme\.later.*core\.actions"
    ):
        _ids("acme.later")
    with pytest.raises(UsageError, match="selects no enrich plugin"):
        _ids("core.*,-core.*")
    assert _ids("acme.later,core.actions") == ["acme.later", "core.actions"]


def test_a_command_of_several_stages_selects_a_plugin_of_either() -> None:
    """The analyze command runs two stages; a plugin of one of them is enough."""
    stages = (ENRICH, ANALYZE)
    with pytest.raises(UsageError, match="selects no enrich or analyze plugin"):
        engine.select("core.terminal", *stages)
    assert [p.id for p in engine.select("core.summary", *stages)] == ["core.summary"]


def test_a_malformed_declaration_refuses_analyze_before_anything_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The order is checked before the store is read, so no report is written."""
    source = plugin_source("acme.probe").replace("reads = ()", 'reads = ("actions",)')
    _install(tmp_path, monkeypatch, "acme.probe", source)
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "src" / "build")
    code = main(["analyze", "--store", str(store.root), "--plugins=core.*,acme.probe"])
    assert code == 1
    assert capsys.readouterr().err == (
        'ERROR: plugin acme.probe: reads holds "actions", which is not a data type\n'
    )
    assert not store.report_path(store.find_build()).exists()


def test_a_class_instead_of_a_plugin_object_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry point names an object; a class would fail on every attribute later."""
    source = plugin_source("acme.probe") + "\nPLUGIN = Probe\n"
    _install(tmp_path, monkeypatch, "acme.probe", source)
    with pytest.raises(PluginError, match=r"acme\.probe.*must name a plugin object, not a class"):
        _ids("acme.probe")


def test_a_plugin_module_that_exits_on_import_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SystemExit at import is a refusal of that plugin, not the end of the process."""
    _install(tmp_path, monkeypatch, "acme.probe", "raise SystemExit(2)\n")
    with pytest.raises(PluginError, match=r"acme\.probe.*cannot be imported.*SystemExit"):
        _ids("acme.probe")


def test_choosing_the_built_ins_imports_no_heavy_module() -> None:
    """Every command loads plugins; the registry and core.* must not pull in the big libraries."""
    code = (
        "import sys\n"
        "import longpole.plugins.registry\n"
        "from longpole.plugins import api, engine\n"
        "engine.select('core.*', api.ENRICH)\n"
        "engine.select('core.*', api.ANALYZE)\n"
        "engine.select('core.*', api.EXPORT)\n"
        "import longpole.plugins.core_summary\n"
        "import longpole.plugins.core_critical_path\n"
        "import longpole.plugins.core_timeline\n"
        "import longpole.plugins.core_utilization\n"
        "import longpole.plugins.core_sizes\n"
        "import longpole.plugins.core_markdown\n"
        "import longpole.plugins.core_perfetto\n"
        "import longpole.plugins.core_terminal\n"
        "import longpole.cli\n"
        "assert 'networkx' not in sys.modules\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_the_same_entry_point_seen_twice_is_one_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A package visible on sys.path twice is not a duplicate claim."""
    entry = registry.EntryPoint(name="acme.probe", value="x:PLUGIN", group="longpole.plugins")

    def twice(*, group: str) -> list[registry.EntryPoint]:
        assert group == "longpole.plugins"
        return [entry, entry]

    monkeypatch.setattr(registry, "entry_points", twice)
    assert registry.available()["acme.probe"] == (entry,)


def test_a_mask_that_matches_nothing_gets_a_debug_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Not an error, since the masks are shared by stages and longpole versions; but visible."""
    with caplog.at_level(logging.DEBUG, logger="longpole"):
        assert _ids("core.*,acme.later") == [
            "core.actions",
            "core.critical_path",
            "core.custom",
            "core.files",
            "core.link_inputs",
            "core.markdown",
            "core.perfetto",
            "core.schedule",
            "core.sizes",
            "core.summary",
            "core.terminal",
            "core.tests",
            "core.timeline",
            "core.utilization",
        ]
    assert "--plugins acme.later matches no known plugin" in caplog.text


@pytest.mark.parametrize(
    ("original", "wrong"),
    [
        ("id = 'acme.probe'", "id = 5"),
        ('version = "1.0"', "version = 1"),
    ],
)
def test_attributes_of_the_wrong_type_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: str, wrong: str
) -> None:
    """Id and version must be strings; anything else is refused."""
    source = plugin_source("acme.probe").replace(original, wrong)
    assert source != plugin_source("acme.probe")
    _install(tmp_path, monkeypatch, "acme.probe", source)
    with pytest.raises(PluginError, match=r"acme\.probe has no"):
        _ids("acme.probe")
