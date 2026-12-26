"""The plugins installed packages provide, and how ``--plugin`` ids choose and load them.

Packages register plugins under the ``longpole.plugins`` entry point group.
Nothing is imported until a plugin is chosen and loaded, because a package
that is merely installed must not be able to slow down or break a command.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from importlib.metadata import EntryPoint, entry_points

from longpole.errors import PluginError, UsageError
from longpole.plugins.api import ENTRY_POINT_GROUP, PLUGIN_API_VERSION, Plugin

log = logging.getLogger(__name__)

ID_PATTERN = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")
"""What a plugin id looks like."""


def available() -> dict[str, tuple[EntryPoint, ...]]:
    """Entry points of every installed plugin, by plugin id, nothing imported.

    The ids ``core`` and ``core.*`` are reserved for longpole: a package that
    claims one is ignored, like a name that is not a valid id, with a warning.
    Several packages may claim one id; :func:`load` refuses it, so it hurts
    only a run that selects that id.
    """
    found: dict[str, list[EntryPoint]] = {}
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        if not ID_PATTERN.fullmatch(ep.name):
            log.warning(
                "plugin entry point %r (%s) ignored: not a valid plugin id", ep.name, ep.value
            )
        elif ep.name == "core" or ep.name.startswith("core."):
            log.warning(
                "plugin entry point %r (%s) ignored: core.* ids are reserved", ep.name, ep.value
            )
        else:
            found.setdefault(ep.name, []).append(ep)
    return {plugin_id: tuple(found[plugin_id]) for plugin_id in sorted(found)}


def load(entries: Sequence[EntryPoint]) -> Plugin:
    """Import the plugin an id's entry points name and check it fits this longpole.

    Raises:
        PluginError: Several packages provide the id, the import fails, the
            object is a class, lacks ``id``, ``version`` or ``api_version`` or
            has them with the wrong types, has no ``enrich`` method, its ``id``
            is not the entry point name, or it was written for another plugin
            API version.
    """
    name = entries[0].name
    if len(entries) > 1:
        values = ", ".join(entry.value for entry in entries)
        raise PluginError(
            f"plugin {name} is provided by several packages ({values}); "
            f"uninstall one or leave {name} out of --plugin"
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
    # Without the hook the plugin would do nothing, and a run that asked for it
    # would look as if it had run.
    if not callable(getattr(loaded, "enrich", None)):
        raise PluginError(f"plugin {name} has no enrich method")
    if loaded.id != name:
        raise PluginError(f"plugin entry point {name} holds a plugin whose id is {loaded.id!r}")
    return loaded


def select(ids: Iterable[str]) -> tuple[Plugin, ...]:
    """Load the plugins with these ids, in id order.

    Raises:
        UsageError: An id is not an installed plugin, the core ids included.
        PluginError: A plugin cannot be loaded (see :func:`load`).
    """
    chosen = set(ids)
    if not chosen:
        return ()
    known = available()
    if unknown := sorted(chosen - known.keys()):
        raise UsageError(
            f"--plugin {', '.join(unknown)}: not an installed plugin; "
            f"installed: {', '.join(known) or 'none'}"
        )
    return tuple(load(known[plugin_id]) for plugin_id in sorted(chosen))
