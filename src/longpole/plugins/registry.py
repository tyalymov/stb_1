"""The plugins this longpole has, where they come from and how one is loaded.

Built-in plugins and the ones other packages register under the
``longpole.plugins`` entry point group are all described by entry points.
Nothing is imported until a plugin is chosen and loaded, because a package
that is merely installed must not be able to slow down or break a capture.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from importlib.metadata import EntryPoint, entry_points
from typing import Protocol

from longpole.errors import PluginError, UsageError
from longpole.plugins import core_cmake
from longpole.plugins.api import ENTRY_POINT_GROUP, PLUGIN_API_VERSION, CaptureHook, Plugin
from longpole.plugins.masks import parse_masks, select

log = logging.getLogger(__name__)

BUILTIN = (
    EntryPoint(
        name=core_cmake.ID, value="longpole.plugins.core_cmake:PLUGIN", group=ENTRY_POINT_GROUP
    ),
)
"""Built-in plugins, loaded the same way and with the same checks as external ones."""

_ID = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")


class CapturePlugin(Plugin, CaptureHook, Protocol):
    """A plugin that has the capture hook."""


CAPTURE_PLUGINS: dict[str, CapturePlugin] = {core_cmake.PLUGIN.id: core_cmake.PLUGIN}
"""Capture plugins by id."""


def select_capture_plugins(masks: str) -> list[CapturePlugin]:
    """The capture plugins a ``--plugins`` value chooses, sorted by id.

    The same masks go to every stage of longpole, so a plain mask that
    matches no capture plugin (one for a later stage, or a later longpole)
    is not an error and only gets a debug line.

    Raises:
        UsageError: A mask is malformed, or no capture plugin is chosen.
    """
    parsed = parse_masks(masks)
    for mask in parsed:
        if not mask.startswith("-") and not select([mask], CAPTURE_PLUGINS):
            log.debug("--plugins %s matches no capture plugin", mask)
    chosen = select(parsed, CAPTURE_PLUGINS)
    if not chosen:
        raise UsageError(
            f"--plugins {masks!r} selects no capture plugin; this longpole has only "
            f"{', '.join(CAPTURE_PLUGINS)}"
        )
    return [CAPTURE_PLUGINS[plugin_id] for plugin_id in chosen]


def available() -> dict[str, tuple[EntryPoint, ...]]:
    """Entry points of every known plugin, by plugin id, nothing imported.

    The ids ``core`` and ``core.*`` belong to built-ins: an installed package
    claiming one is ignored, since the default mask ``core.*`` would
    otherwise switch its code on without anyone selecting it. Names that are
    not valid ids are ignored too. Both get a warning. Several packages may
    claim one id; that is kept here and refused by :func:`load`, so it hurts
    only a run that selects that id.
    """
    found: dict[str, list[EntryPoint]] = {ep.name: [ep] for ep in BUILTIN}
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        if not _ID.fullmatch(ep.name):
            log.warning(
                "plugin entry point %r (%s) ignored: not a valid plugin id", ep.name, ep.value
            )
        elif ep.name == "core" or ep.name.startswith("core."):
            log.warning(
                "plugin entry point %r (%s) ignored: core.* ids are reserved", ep.name, ep.value
            )
        elif ep not in found.setdefault(ep.name, []):
            found[ep.name].append(ep)
    return {plugin_id: tuple(found[plugin_id]) for plugin_id in sorted(found)}


def load(entries: Sequence[EntryPoint]) -> Plugin:
    """Import the plugin an id's entry points name and check it fits this longpole.

    Raises:
        PluginError: Several packages provide the id, the import fails, the
            object lacks ``id``, ``version``, ``api_version`` or ``requires``
            or has them with the wrong types, its ``id`` is not the entry
            point name, or it was written for another plugin API version.
    """
    name = entries[0].name
    if len(entries) > 1:
        values = ", ".join(entry.value for entry in entries)
        raise PluginError(
            f"plugin {name} is provided by several packages ({values}); "
            f"uninstall one or leave {name} out of --plugins"
        )
    try:
        loaded = entries[0].load()
    except Exception as exc:  # any failure of foreign code is a refusal, not a crash
        raise PluginError(
            f"plugin {name} ({entries[0].value}) cannot be imported: {type(exc).__name__}: {exc}"
        ) from exc
    api_version = getattr(loaded, "api_version", None)
    if not isinstance(api_version, int) or isinstance(api_version, bool):
        raise PluginError(f"plugin {name} has no integer api_version")
    if api_version != PLUGIN_API_VERSION:
        raise PluginError(
            f"plugin {name} was written for plugin API {api_version}; "
            f"this longpole provides API {PLUGIN_API_VERSION}"
        )
    for attribute in ("id", "version"):
        if not isinstance(getattr(loaded, attribute, None), str):
            raise PluginError(f"plugin {name} has no string {attribute}")
    requires = getattr(loaded, "requires", None)
    if not isinstance(requires, tuple) or not all(isinstance(item, str) for item in requires):  # pyright: ignore[reportUnknownVariableType]
        raise PluginError(f"plugin {name} has no requires tuple of strings")
    if loaded.id != name:
        raise PluginError(f"plugin entry point {name} holds a plugin whose id is {loaded.id!r}")
    return loaded
