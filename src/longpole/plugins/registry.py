"""The plugins installed packages provide, and how a ``--plugins`` value chooses and loads them.

Packages register plugins under the ``longpole.plugins`` entry point group.
Nothing is imported until a plugin is chosen and loaded, because a package
that is merely installed must not be able to slow down or break a command.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from importlib.metadata import EntryPoint, entry_points

from longpole.errors import PluginError, UsageError
from longpole.plugins.api import ENTRY_POINT_GROUP, PLUGIN_API_VERSION, Plugin
from longpole.plugins.masks import parse_masks
from longpole.plugins.masks import select as select_ids

log = logging.getLogger(__name__)

ID_PATTERN = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")
"""What a plugin id looks like."""


def available() -> dict[str, tuple[EntryPoint, ...]]:
    """Entry points of every known plugin, by plugin id, nothing imported.

    The ids ``core`` and ``core.*`` name the steps longpole always runs: an
    installed package claiming one is ignored, so that its plugin is never
    mistaken for a part of longpole. Names that are
    not valid ids are ignored too. Both get a warning. Several packages may
    claim one id; that is kept here and refused by :func:`load`, so it hurts
    only a run that selects that id.
    """
    found: dict[str, list[EntryPoint]] = {}
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        if not ID_PATTERN.fullmatch(ep.name):
            log.warning(
                "plugin entry point %r (%s) ignored: not a valid plugin id", ep.name, ep.value
            )
        elif is_core(ep.name):
            log.warning(
                "plugin entry point %r (%s) ignored: core.* ids are reserved", ep.name, ep.value
            )
        elif ep not in found.setdefault(ep.name, []):
            found[ep.name].append(ep)
    return {plugin_id: tuple(found[plugin_id]) for plugin_id in sorted(found)}


def is_core(name: str) -> bool:
    """Whether ``name`` is ``core`` or under it, the ids reserved for longpole itself."""
    return name == "core" or name.startswith("core.")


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
    # Without the hook the plugin would do nothing, and a run that asked for it
    # would look as if it had run.
    if not callable(getattr(loaded, "enrich", None)):
        raise PluginError(f"plugin {name} has no enrich method")
    if loaded.id != name:
        raise PluginError(f"plugin entry point {name} holds a plugin whose id is {loaded.id!r}")
    return loaded


def select(masks: str) -> tuple[Plugin, ...]:
    """Load the plugins a ``--plugins`` value chooses, in id order.

    A mask that names the core is refused, since the core always runs and
    ``-core.schedule`` would look as if it turned the waits off: an id
    ``core`` or ``core.<name>``, or a glob that matches ``core`` and no known
    plugin (``core*``, ``?ore``).
    A plain mask that matches no known plugin (one for a later longpole) is
    not an error and only gets a debug line. Only the chosen plugins are
    imported.

    Raises:
        UsageError: A mask is malformed or names the core.
        PluginError: A chosen plugin cannot be loaded (see
            :func:`load`).
    """
    parsed = parse_masks(masks)
    known = available()
    ids = list(known)
    for mask in parsed:
        pattern = mask.removeprefix("-")
        # "*" or "c*" also match the core, but they choose plugins too.
        names_core = select_ids([pattern], ["core"]) and not select_ids([pattern], ids)
        if is_core(pattern) or names_core:
            raise UsageError(
                f"--plugins {masks!r}: mask {mask!r} matches only ids reserved for the core "
                "(core, core.*); --plugins chooses only plugins outside the core"
            )
    for mask in parsed:
        if not mask.startswith("-") and not select_ids([mask], ids):
            log.debug("--plugins %s matches no known plugin", mask)
    return tuple(load(known[plugin_id]) for plugin_id in select_ids(parsed, ids))
