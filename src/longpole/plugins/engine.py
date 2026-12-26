"""Choosing the plugins and running one.

:func:`select` loads the built-ins and the plugins a ``--plugins`` value
chooses, in id order. Each stage runs the loaded plugins that have its hook
in that order, one at a time, through :func:`run`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import cast

from longpole.errors import UsageError
from longpole.model import PluginStatus
from longpole.plugins import registry
from longpole.plugins.api import Plugin, Stage
from longpole.plugins.masks import parse_masks
from longpole.plugins.masks import select as select_ids

log = logging.getLogger(__name__)


def select(masks: str) -> tuple[Plugin, ...]:
    """Load the built-in plugins and the ones a ``--plugins`` value chooses, in id order.

    The built-ins (the exporters) are always loaded, so masks choose only among
    plugins outside the core. A mask that names the core is refused, since
    ``core.*,-core.sizes`` would otherwise look as if it dropped a section: an
    id ``core`` or ``core.<name>``, or a glob that matches built-in ids and no
    other known plugin (``core*``, ``?ore.*``, ``-[c]ore.terminal``). A plain
    mask that matches no known plugin (one for a later longpole) is not an
    error and only gets a debug line. Only the built-ins and the chosen
    plugins are imported.

    Raises:
        UsageError: A mask is malformed or names the core.
        PluginError: A chosen plugin cannot be loaded (see
            :func:`longpole.plugins.registry.load`).
    """
    parsed = parse_masks(masks)
    known = registry.available()
    core = [plugin_id for plugin_id in known if registry.is_core(plugin_id)]
    optional = [plugin_id for plugin_id in known if not registry.is_core(plugin_id)]
    for mask in parsed:
        pattern = mask.removeprefix("-")
        # "*" or "c*" also match the core, but they choose plugins outside it too.
        names_core = select_ids([pattern], ["core", *core]) and not select_ids([pattern], optional)
        if registry.is_core(pattern) or names_core:
            raise UsageError(
                f"--plugins {masks!r}: mask {mask!r} matches only built-in ids (core, core.*), "
                "which are always on; --plugins chooses only plugins outside the core"
            )
    for mask in parsed:
        if not mask.startswith("-") and not select_ids([mask], optional):
            log.debug("--plugins %s matches no known plugin", mask)
    chosen = sorted((*core, *select_ids(parsed, optional)))
    return tuple(registry.load(known[plugin_id]) for plugin_id in chosen)


def run(stage: Stage, plugin: Plugin, call: Callable[[], tuple[str, ...]]) -> PluginStatus:
    """Run one plugin's hook through ``call``, time it and say how it ended.

    Raising, exiting or returning anything but a tuple of strings marks the
    plugin failed: one plugin failing must not stop the others. Export discards
    what a failed plugin drew; analyze has nothing to undo, as a plugin writes
    to a copy of the graph; report rolls back what a failed plugin wrote, so its
    ``call`` checks the result with :func:`checked` inside the savepoint. Warnings
    and the failure are logged.
    """
    started = time.monotonic()
    warnings: tuple[str, ...] = ()
    message: str | None = None
    try:
        warnings = checked(stage, call())
    except (Exception, SystemExit) as exc:  # a plugin failing is data for the report
        message = f"{type(exc).__name__}: {exc}"
    elapsed_ms = round((time.monotonic() - started) * 1000)
    for warning in warnings:
        log.warning("%s: %s", plugin.id, warning)
    if message is not None:
        log.error("%s failed in %s: %s", plugin.id, stage, message)
    return PluginStatus(
        id=plugin.id,
        version=plugin.version,
        status="ok" if message is None else "failed",
        elapsed_ms=elapsed_ms,
        message=message,
        warnings=warnings,
    )


def checked(stage: Stage, result: object) -> tuple[str, ...]:
    """The warnings a hook returned; plugin code is untyped at runtime, so look.

    Raises:
        TypeError: The result is not a tuple of strings.
    """
    kind = type(result).__name__
    items = cast("tuple[object, ...]", result) if isinstance(result, tuple) else None
    if items is not None and all(isinstance(item, str) for item in items):
        return cast("tuple[str, ...]", items)
    raise TypeError(f"{stage} hook returned {kind}, not a tuple of warnings")
