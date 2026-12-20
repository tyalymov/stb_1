"""Plugins come from built-ins and installed packages, and only the chosen ones are imported."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import pytest

from longpole.errors import PluginError, UsageError
from longpole.plugins import engine, registry
from longpole.plugins.api import ANALYZE, ASSEMBLE, ENRICH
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
    return [plugin.id for plugin in engine.select(masks, ASSEMBLE)]


def test_an_installed_plugin_that_is_not_selected_is_never_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken package cannot hurt a run that does not select it."""
    module = _install(tmp_path, monkeypatch, "acme.probe", "raise RuntimeError('imported')\n")
    assert "acme.probe" in registry.available()
    assert _ids("core.*") == [
        "core.cmake",
        "core.actions",
        "core.files",
        "core.custom",
        "core.link_inputs",
        "core.markdown",
        "core.sizes",
        "core.summary",
        "core.terminal",
        "core.tests",
        "core.schedule",
        "core.critical_path",
        "core.timeline",
        "core.perfetto",
        "core.utilization",
    ]
    assert module not in sys.modules


def test_a_selected_plugin_loads_and_runs_in_id_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default-style mask and an explicit id together give both, ordered by id."""
    _install(tmp_path, monkeypatch, "acme.probe")
    assert _ids("core.*,acme.probe") == [
        "acme.probe",
        "core.cmake",
        "core.actions",
        "core.files",
        "core.custom",
        "core.link_inputs",
        "core.markdown",
        "core.sizes",
        "core.summary",
        "core.terminal",
        "core.tests",
        "core.schedule",
        "core.critical_path",
        "core.timeline",
        "core.perfetto",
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
    assert "core.cmake" in known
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
        "core.cmake",
        "core.actions",
        "core.files",
        "core.custom",
        "core.link_inputs",
        "core.markdown",
        "core.sizes",
        "core.summary",
        "core.terminal",
        "core.tests",
        "core.schedule",
        "core.critical_path",
        "core.timeline",
        "core.perfetto",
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


def test_requirements_are_checked_over_the_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A requirement that is installed but not selected says so; once selected it orders."""
    _install(
        tmp_path, monkeypatch, "acme.probe", plugin_source("acme.probe", requires=("core.cmake",))
    )
    with pytest.raises(
        PluginError, match=r"acme\.probe requires core\.cmake.*installed but not selected"
    ):
        _ids("acme.probe")
    assert _ids("core.cmake,acme.probe") == ["core.cmake", "acme.probe"]


def test_a_stage_with_no_plugin_that_has_its_hook_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Selecting only plugins for other stages (or none) cannot run assemble."""
    _install(tmp_path, monkeypatch, "acme.later", plugin_source("acme.later", hook=False))
    with pytest.raises(
        UsageError, match=r"selects no assemble plugin; known plugins: .*acme\.later.*core\.cmake"
    ):
        _ids("acme.later")
    with pytest.raises(UsageError, match="selects no assemble plugin"):
        _ids("core.*,-core.*")
    assert _ids("acme.later,core.cmake") == ["acme.later", "core.cmake"]


def test_a_command_of_several_stages_checks_requirements_across_them() -> None:
    """The analyze command runs three stages; a requirement in any of them must be selected."""
    stages = (ASSEMBLE, ENRICH, ANALYZE)
    with pytest.raises(
        PluginError, match=r"core\.summary requires core\.actions.*installed but not selected"
    ):
        engine.select("core.summary", *stages)
    with pytest.raises(UsageError, match="selects no assemble, enrich or analyze plugin"):
        engine.select("core.terminal", *stages)
    chosen = [p.id for p in engine.select("core.cmake,core.actions,core.summary", *stages)]
    assert chosen == ["core.cmake", "core.actions", "core.summary"]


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
        "assert 'longpole.plugins.core_cmake' not in sys.modules\n"
        "from longpole.plugins import api, engine\n"
        "engine.select('core.*', api.ASSEMBLE)\n"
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
            "core.cmake",
            "core.actions",
            "core.files",
            "core.custom",
            "core.link_inputs",
            "core.markdown",
            "core.sizes",
            "core.summary",
            "core.terminal",
            "core.tests",
            "core.schedule",
            "core.critical_path",
            "core.timeline",
            "core.perfetto",
            "core.utilization",
        ]
    assert "--plugins acme.later matches no known plugin" in caplog.text


@pytest.mark.parametrize(
    ("original", "wrong"),
    [
        ("requires = ()", 'requires = ["core.cmake"]'),
        ("id = 'acme.probe'", "id = 5"),
        ('version = "1.0"', "version = 1"),
    ],
)
def test_attributes_of_the_wrong_type_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: str, wrong: str
) -> None:
    """Requires must be a tuple, id and version strings; anything else is refused."""
    source = plugin_source("acme.probe").replace(original, wrong)
    assert source != plugin_source("acme.probe")
    _install(tmp_path, monkeypatch, "acme.probe", source)
    with pytest.raises(PluginError, match=r"acme\.probe has no"):
        _ids("acme.probe")
