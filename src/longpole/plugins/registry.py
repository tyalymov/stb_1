"""Plugins come from the ``longpole.plugins`` entry point group.

Nothing is imported until a plugin is chosen, so a package that is merely installed cannot
slow down or break a command.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from importlib.metadata import EntryPoint, entry_points

from longpole.errors import PluginError, UsageError
from longpole.plugins.api import PLUGIN_API_VERSION, Plugin


def load(entries: Sequence[EntryPoint]) -> Plugin:
    """Import the plugin an id's entry points name and check it fits this longpole."""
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
    """Load the plugins with these ids, in id order."""
    known: dict[str, list[EntryPoint]] = {}
    for ep in entry_points(group="longpole.plugins"):
        known.setdefault(ep.name, []).append(ep)
    chosen = sorted(set(ids))
    if unknown := [plugin_id for plugin_id in chosen if plugin_id not in known]:
        raise UsageError(
            f"--plugin {', '.join(unknown)}: not an installed plugin; "
            f"installed: {', '.join(sorted(known)) or 'none'}"
        )
    return tuple(load(known[plugin_id]) for plugin_id in chosen)
