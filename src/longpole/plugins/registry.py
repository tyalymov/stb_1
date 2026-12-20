"""The plugins this longpole has, where they come from and how one is loaded.

Built-in plugins and the ones other packages register under the
``longpole.plugins`` entry point group are all described by entry points.
Nothing is imported until a plugin is chosen and loaded, because a package
that is merely installed must not be able to slow down or break a command.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from importlib.metadata import EntryPoint, entry_points

from longpole.errors import PluginError
from longpole.plugins.api import ENTRY_POINT_GROUP, PLUGIN_API_VERSION, Plugin

log = logging.getLogger(__name__)

BUILTIN = (
    EntryPoint(
        name="core.actions", value="longpole.plugins.core_actions:PLUGIN", group=ENTRY_POINT_GROUP
    ),
    EntryPoint(
        name="core.cmake", value="longpole.plugins.core_cmake:PLUGIN", group=ENTRY_POINT_GROUP
    ),
    EntryPoint(
        name="core.custom", value="longpole.plugins.core_custom:PLUGIN", group=ENTRY_POINT_GROUP
    ),
    EntryPoint(
        name="core.files", value="longpole.plugins.core_files:PLUGIN", group=ENTRY_POINT_GROUP
    ),
    EntryPoint(
        name="core.link_inputs",
        value="longpole.plugins.core_link_inputs:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.schedule",
        value="longpole.plugins.core_schedule:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.critical_path",
        value="longpole.plugins.core_critical_path:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.utilization",
        value="longpole.plugins.core_utilization:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.sizes", value="longpole.plugins.core_sizes:PLUGIN", group=ENTRY_POINT_GROUP
    ),
    EntryPoint(
        name="core.timeline",
        value="longpole.plugins.core_timeline:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.markdown",
        value="longpole.plugins.core_markdown:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.perfetto",
        value="longpole.plugins.core_perfetto:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.summary", value="longpole.plugins.core_summary:PLUGIN", group=ENTRY_POINT_GROUP
    ),
    EntryPoint(
        name="core.terminal",
        value="longpole.plugins.core_terminal:PLUGIN",
        group=ENTRY_POINT_GROUP,
    ),
    EntryPoint(
        name="core.tests", value="longpole.plugins.core_tests:PLUGIN", group=ENTRY_POINT_GROUP
    ),
)
"""Built-in plugins, loaded the same way and with the same checks as external ones.

Named by literals so that importing this module does not import any plugin."""

_ID = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")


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
            object is a class, lacks ``id``, ``version``, ``api_version`` or ``requires``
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
    except (Exception, SystemExit) as exc:  # foreign code failing, even by exiting, is a refusal
        raise PluginError(
            f"plugin {name} ({entries[0].value}) cannot be imported: {type(exc).__name__}: {exc}"
        ) from exc
    if isinstance(loaded, type):
        raise PluginError(
            f"plugin {name} ({entries[0].value}): the entry point must name a plugin object, "
            f"not a class"
        )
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
