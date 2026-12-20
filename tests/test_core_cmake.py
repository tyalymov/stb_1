"""The core.cmake plugin fits the plugin API of this longpole."""

from __future__ import annotations

from longpole.plugins import api, core_cmake


def test_the_plugin_object_satisfies_the_api_for_this_longpole() -> None:
    """core.cmake declares the current API version and has the assemble hook."""
    assert isinstance(core_cmake.PLUGIN, api.AssembleHook)
    assert core_cmake.PLUGIN.api_version == api.PLUGIN_API_VERSION == 1
    assert core_cmake.PLUGIN.requires == ()
