"""Choosing the plugins, putting them in the order of the data they share, and running one.

A plugin with the analyze hook declares ``reads`` and ``writes``,
tuples of data types: a core node or edge type (``action``, ``waited_for``),
a plugin's own type ``<plugin id>.<name>``, a report section
``section:<plugin id>`` or a plugin's ``ext`` entries ``ext:<plugin id>``.
:func:`order` checks the declarations of a selection and puts every writer of
a type before every reader of it. ``analyze`` refuses a selection the check
refuses before any plugin runs, and trusts the order after that. ``export``
runs each exporter on its own through :func:`run`; exporters declare nothing.
"""

from __future__ import annotations

import heapq
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from itertools import pairwise
from typing import cast

from longpole.errors import PluginError, UsageError
from longpole.graphtypes import CORE_EDGE_TYPES, CORE_NODE_TYPES
from longpole.model import PluginStatus
from longpole.plugins import registry
from longpole.plugins.api import AnalyzeHook, Plugin, Stage
from longpole.plugins.masks import parse_masks
from longpole.plugins.masks import select as select_ids

log = logging.getLogger(__name__)

_CORE_TYPES = CORE_NODE_TYPES | CORE_EDGE_TYPES
"""The data types of the core: any plugin may read and write them."""


def select(masks: str, stage: Stage) -> tuple[Plugin, ...]:
    """Load the plugins a ``--plugins`` value chooses, in id order.

    ``stage`` is the stage the command runs. A plain mask that matches no
    known plugin (one for a later longpole) is not an error and only gets a
    debug line. The result is the whole selection, including plugins without
    the stage's hook. Only the chosen plugins are imported.

    Raises:
        UsageError: A mask is malformed, or no chosen plugin has the stage's hook.
        PluginError: A chosen plugin cannot be loaded (see
            :func:`longpole.plugins.registry.load`).
    """
    parsed = parse_masks(masks)
    known = registry.available()
    for mask in parsed:
        if not mask.startswith("-") and not select_ids([mask], known):
            log.debug("--plugins %s matches no known plugin", mask)
    chosen = select_ids(parsed, known)
    plugins = tuple(registry.load(known[plugin_id]) for plugin_id in chosen)
    if not any(_has_hook(plugin, stage) for plugin in plugins):
        raise UsageError(
            f"--plugins {masks!r} selects no {stage} plugin; known plugins: {', '.join(known)}"
        )
    return plugins


def _has_hook(plugin: Plugin, stage: Stage) -> bool:
    """Whether the plugin has the stage's hook, a method named after the stage.

    ``isinstance`` with a hook protocol would also need ``reads`` and
    ``writes``, so a plugin that forgot them would look like one without the
    hook instead of being refused by :func:`order`.
    """
    return callable(getattr(plugin, stage, None))


def order(plugins: Sequence[Plugin]) -> tuple[AnalyzeHook, ...]:
    """The plugins of a selection that have the analyze hook, in run order.

    Every writer of a type comes before every reader of it, and ties go by
    id. A plugin may read what it writes itself. The error names the first
    problem found, by plugin id and then by type.

    Raises:
        PluginError: Two plugins share an id; a plugin with the analyze hook
            lacks ``reads`` or ``writes``, declares something that is not a
            data type, or declares a type it may not write, such as one of
            a selected plugin whose id extends its own; a type is read that
            no selected plugin writes; or the plugins read each other's
            data in a cycle.
    """
    repeated = sorted(plugin_id for plugin_id, n in Counter(p.id for p in plugins).items() if n > 1)
    if repeated:
        raise PluginError(f"plugin ids must be unique; given more than once: {', '.join(repeated)}")
    selected = {plugin.id for plugin in plugins}
    by_id = {plugin.id: plugin for plugin in plugins if _has_hook(plugin, "analyze")}
    reads: dict[str, frozenset[str]] = {}
    writes: dict[str, frozenset[str]] = {}
    for plugin_id in sorted(by_id):
        reads[plugin_id], writes[plugin_id] = _declarations(by_id[plugin_id], selected)
    writers: dict[str, set[str]] = {}
    for plugin_id, types in writes.items():
        for type_ in types:
            writers.setdefault(type_, set()).add(plugin_id)
    for plugin_id in sorted(by_id):
        unwritten = sorted(reads[plugin_id] - writers.keys())
        if unwritten:
            raise PluginError(
                f'plugin {plugin_id} reads "{unwritten[0]}", which no selected plugin writes'
            )
    # The plugins each one must wait for: the writers of what it reads, itself aside.
    needs = {
        plugin_id: {w for type_ in types for w in writers[type_]} - {plugin_id}
        for plugin_id, types in reads.items()
    }
    waiting = {plugin_id: len(found) for plugin_id, found in needs.items()}
    ready = [plugin_id for plugin_id, count in waiting.items() if count == 0]
    heapq.heapify(ready)
    ordered: list[AnalyzeHook] = []
    while ready:
        plugin_id = heapq.heappop(ready)
        # The declarations are checked above, so the plugin is a whole analyze hook.
        ordered.append(cast("AnalyzeHook", by_id[plugin_id]))
        for other, found in needs.items():
            if plugin_id in found:
                waiting[other] -= 1
                if waiting[other] == 0:
                    heapq.heappush(ready, other)
    if len(ordered) < len(by_id):
        stuck = {plugin_id for plugin_id, count in waiting.items() if count > 0}
        raise PluginError(
            "plugins read each other's data in a cycle: "
            + _find_cycle(needs, stuck, reads=reads, writes=writes)
        )
    return tuple(ordered)


def _declarations(plugin: Plugin, selected: Iterable[str]) -> tuple[frozenset[str], frozenset[str]]:
    """What a plugin with the analyze hook reads and writes.

    A type ``a.b.t`` belongs to ``a.b`` when both ``a`` and ``a.b`` are
    among the ``selected`` ids, so ``a`` may not write it.

    Raises:
        PluginError: A declaration is missing or malformed, or names a type
            the plugin may not write.
    """
    reads = _types(plugin, "reads")
    writes = _types(plugin, "writes")
    own = (f"section:{plugin.id}", f"ext:{plugin.id}")
    for type_ in writes:
        if type_ not in _CORE_TYPES and type_ not in own and not type_.startswith(f"{plugin.id}."):
            raise PluginError(
                f'plugin {plugin.id} declares writes "{type_}"; a plugin writes core types and '
                f"its own {plugin.id}.*, section:{plugin.id} and ext:{plugin.id} only"
            )
        owners = [other for other in selected if type_.startswith(f"{other}.")]
        owner = max(owners, key=len, default=plugin.id)
        if owner != plugin.id:
            raise PluginError(
                f'plugin {plugin.id} declares writes "{type_}", which belongs to plugin {owner}'
            )
    return frozenset(reads), frozenset(writes)


def _types(plugin: Plugin, name: str) -> tuple[str, ...]:
    """The plugin's ``reads`` or ``writes``; plugin code is untyped at runtime, so look.

    Raises:
        PluginError: It is not a tuple of strings, or an item is not a data type.
    """
    value: object = getattr(plugin, name, None)
    items = cast("tuple[object, ...]", value) if isinstance(value, tuple) else None
    if items is None or not all(isinstance(item, str) for item in items):
        raise PluginError(f"plugin {plugin.id} has no {name} tuple of strings")
    types = cast("tuple[str, ...]", items)
    for type_ in types:
        if not _is_data_type(type_):
            raise PluginError(
                f'plugin {plugin.id}: {name} holds "{type_}", which is not a data type'
            )
    return types


def _is_data_type(name: str) -> bool:
    """Whether the name is a core type, ``<plugin id>.<name>``, ``section:<id>`` or ``ext:<id>``."""
    kind, colon, owner = name.partition(":")
    if colon:
        return kind in ("section", "ext") and registry.ID_PATTERN.fullmatch(owner) is not None
    return name in _CORE_TYPES or ("." in name and registry.ID_PATTERN.fullmatch(name) is not None)


def _find_cycle(
    needs: dict[str, set[str]],
    stuck: set[str],
    *,
    reads: dict[str, frozenset[str]],
    writes: dict[str, frozenset[str]],
) -> str:
    """Name a cycle among the plugins Kahn's algorithm could not place, with a type per link.

    Every stuck plugin waits for another stuck one, so walking from any of
    them must come back to a plugin already seen. The walk goes from reader to
    writer; the cycle is told from writer to reader.
    """
    path = [min(stuck)]
    while True:
        following = min(w for w in needs[path[-1]] if w in stuck)
        if following in path:
            cycle = [*path[path.index(following) :], following][::-1]
            break
        path.append(following)
    links: list[str] = []
    for writer, reader in pairwise(cycle):
        type_ = min(reads[reader] & writes[writer])
        links.append(f"{writer} writes {type_}, which {reader} reads")
    return "; ".join(links)


def run(stage: Stage, plugin: Plugin, call: Callable[[], tuple[str, ...]]) -> PluginStatus:
    """Run one plugin's hook through ``call``, time it and say how it ended.

    Raising, exiting or returning anything but a tuple of strings marks the
    plugin failed: one plugin failing must not stop the others. Undoing what a
    failed plugin wrote is the caller's job. Warnings and the failure are logged.
    """
    started = time.monotonic()
    warnings: tuple[str, ...] = ()
    message: str | None = None
    try:
        warnings = _checked(stage, call())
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


def skipped(plugin: Plugin, why: str) -> PluginStatus:
    """The status of an analyze plugin that is not run because data it reads is missing; logged."""
    log.error("%s skipped: %s", plugin.id, why)
    return PluginStatus(
        id=plugin.id, version=plugin.version, status="skipped", elapsed_ms=0, message=why
    )


def _checked(stage: Stage, result: object) -> tuple[str, ...]:
    """The warnings a hook returned; plugin code is untyped at runtime, so look.

    Raises:
        TypeError: The result is not a tuple of strings.
    """
    kind = type(result).__name__
    items = cast("tuple[object, ...]", result) if isinstance(result, tuple) else None
    if items is not None and all(isinstance(item, str) for item in items):
        return cast("tuple[str, ...]", items)
    raise TypeError(f"{stage} hook returned {kind}, not a tuple of warnings")
