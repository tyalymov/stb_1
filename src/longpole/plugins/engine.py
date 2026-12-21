"""Running the plugins of one stage in dependency order.

The plugins a ``--plugins`` selection chose are put in one order, the one
``requires`` dictates. ``analyze`` runs two stages, enrich and analyze, over
that selection, and each stage runs the plugins that have its hook. ``export``
ignores the requirements at run time: it calls :func:`run` for each exporter
on its own.

A requirement means one of two things. If the required plugin has the
stage's hook too, it is a dependency inside the stage: it must be selected,
runs first and must end ``ok``. If it has not, the requirement is on data:
the plugin must have written to the stage's input, so the statuses of the
earlier stages must record it as ``ok``. Whether it is selected now does not
matter, since a plugin without the hook does nothing here.
"""

from __future__ import annotations

import heapq
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from importlib.metadata import EntryPoint
from types import MappingProxyType
from typing import Any, cast

from longpole.errors import PluginError, UsageError
from longpole.model import PluginState, PluginStatus
from longpole.plugins import registry
from longpole.plugins.api import H, Plugin, Stage, StageSpec
from longpole.plugins.masks import parse_masks
from longpole.plugins.masks import select as select_ids

log = logging.getLogger(__name__)


def select(masks: str, *stages: StageSpec[Any]) -> tuple[Plugin, ...]:
    """Load the plugins a ``--plugins`` value chooses and put them in run order.

    ``stages`` are the stages the command runs, in order. A plain mask that matches
    no known plugin (one for a later longpole) is not an error and only gets a debug
    line. The result is the whole selection, including plugins without a hook of
    ``stages``. Only the chosen plugins are imported, and the plugins they require
    from outside the selection, to tell a requirement inside the command from one
    on its input.

    Raises:
        UsageError: A mask is malformed, or no chosen plugin has a hook of ``stages``.
        PluginError: A chosen plugin cannot be loaded, requires a plugin that is
            not installed or one with a hook of ``stages`` that is not selected, or
            the requirements form a cycle (see :func:`order` and
            :func:`longpole.plugins.registry.load`).
    """
    parsed = parse_masks(masks)
    known = registry.available()
    for mask in parsed:
        if not mask.startswith("-") and not select_ids([mask], known):
            log.debug("--plugins %s matches no known plugin", mask)
    chosen = select_ids(parsed, known)
    plugins = tuple(registry.load(known[plugin_id]) for plugin_id in chosen)
    _refuse_unselected(plugins, stages, known)
    ordered = order(plugins)
    if not any(_takes_part(plugin, stages) for plugin in ordered):
        *rest, last = [stage.name for stage in stages]
        listed = f"{', '.join(rest)} or {last}" if rest else last
        raise UsageError(
            f"--plugins {masks!r} selects no {listed} plugin; known plugins: {', '.join(known)}"
        )
    return ordered


def _takes_part(plugin: Plugin, stages: Sequence[StageSpec[Any]]) -> bool:
    """Whether the plugin has the hook of any of the stages."""
    return any(isinstance(plugin, stage.hook) for stage in stages)


def _refuse_unselected(
    plugins: Sequence[Plugin],
    stages: Sequence[StageSpec[Any]],
    known: Mapping[str, Sequence[EntryPoint]],
) -> None:
    """Refuse a requirement inside the command that the selection leaves out.

    A required plugin outside the selection is loaded to see its hooks: with a
    hook of ``stages`` it would have to run in this command first, so it must be
    selected; without one, the requirement is on the input and :func:`run_stage`
    checks it.

    Raises:
        PluginError: A plugin with a hook of ``stages`` requires one that is not
            installed, or one with a hook of ``stages`` that is not selected.
    """
    selected = {plugin.id for plugin in plugins}
    for plugin in plugins:
        if not _takes_part(plugin, stages):
            continue
        for required in sorted(set(plugin.requires) - selected):
            if required not in known:
                raise PluginError(f"plugin {plugin.id} requires {required}, which is not installed")
            if _takes_part(registry.load(known[required]), stages):
                raise PluginError(
                    f"plugin {plugin.id} requires {required}, which is installed but not "
                    f"selected; select it in --plugins"
                )


def order(plugins: Sequence[Plugin]) -> tuple[Plugin, ...]:
    """Put a selection in run order: required plugins first, ties by id.

    Requirements outside the selection play no part in the order; they are
    requirements on the stage's input (see :func:`run_stage`).

    Raises:
        PluginError: Two plugins share an id, or the requirements form a cycle.
    """
    by_id = {plugin.id: plugin for plugin in plugins}
    if len(by_id) < len(plugins):
        twice = sorted({p.id for p in plugins if [q.id for q in plugins].count(p.id) > 1})
        raise PluginError(f"plugin id {', '.join(twice)} is given more than once")
    waiting = {plugin.id: len(set(plugin.requires) & by_id.keys()) for plugin in plugins}
    ready = [plugin_id for plugin_id, count in waiting.items() if count == 0]
    heapq.heapify(ready)
    ordered: list[Plugin] = []
    while ready:
        plugin_id = heapq.heappop(ready)
        ordered.append(by_id[plugin_id])
        for other in plugins:
            if plugin_id in other.requires:
                waiting[other.id] -= 1
                if waiting[other.id] == 0:
                    heapq.heappush(ready, other.id)
    if len(ordered) < len(plugins):
        stuck = {plugin_id for plugin_id, count in waiting.items() if count > 0}
        raise PluginError(f"plugins require each other in a cycle: {_find_cycle(by_id, stuck)}")
    return tuple(ordered)


def _find_cycle(by_id: dict[str, Plugin], stuck: set[str]) -> str:
    """Name a cycle among the plugins Kahn's algorithm could not place.

    Every stuck plugin requires another stuck one, so walking requirements
    from any of them must come back to a plugin already seen.
    """
    path = [min(stuck)]
    while True:
        following = min(r for r in by_id[path[-1]].requires if r in stuck)
        if following in path:
            return " -> ".join([*path[path.index(following) :], following])
        path.append(following)


def run_stage(
    stage: StageSpec[H],
    plugins: Sequence[Plugin],
    invoke: Callable[[H], tuple[str, ...]],
    prior: Mapping[str, PluginState] = MappingProxyType({}),
    on_failure: Callable[[str], None] | None = None,
) -> tuple[PluginStatus, ...]:
    """Run ``invoke`` for each plugin that has the stage's hook, in the order given.

    ``plugins`` must already be in run order (see :func:`order`). ``invoke``
    gets the plugin as its hook and returns warnings; it runs through
    :func:`run`, which says when the plugin failed. Plugins without the hook
    get no status.

    A plugin is skipped when a requirement is not met. One with the stage's
    hook must have ended ``ok`` here; the reason then names the failure it
    goes back to. Any other must be recorded ``ok`` in ``prior``, which maps
    plugin ids to how they ended in the stages that wrote the input (see
    :func:`prior_states`). ``on_failure`` is called with the id of a plugin
    that failed, before the next plugin runs, so a stage can undo what the
    plugin had written and later plugins never build on it.
    """
    here = {plugin.id for plugin in plugins if isinstance(plugin, stage.hook)}
    # For each plugin that did not end ok here: the failure it goes back to.
    cause: dict[str, _Unmet] = {}
    statuses: list[PluginStatus] = []
    for plugin in plugins:
        if not isinstance(plugin, stage.hook):
            continue
        unmet = _unmet(plugin, here, cause, prior)
        if unmet is not None:
            cause[plugin.id] = unmet
            log.error("%s skipped in %s: %s", plugin.id, stage.name, unmet.message)
            statuses.append(
                PluginStatus(
                    id=plugin.id,
                    version=plugin.version,
                    status="skipped",
                    elapsed_ms=0,
                    message=unmet.message,
                )
            )
            continue
        status = run(stage.name, plugin, partial(invoke, cast("H", plugin)))
        if status.status == "failed":
            cause[plugin.id] = _Unmet(plugin.id, "failed", earlier=False)
            if on_failure is not None:
                on_failure(plugin.id)
        statuses.append(status)
    return tuple(statuses)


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


def prior_states(*stages: Sequence[PluginStatus]) -> dict[str, PluginState]:
    """How each plugin ended in the stages that wrote an input, for ``run_stage(prior=...)``.

    Each argument is the status table one earlier stage recorded. A plugin
    that ended differently in two stages gets the worse outcome, failed, then
    skipped, then ok, since its data is only as complete as its worst stage.
    A plugin in no table wrote nothing to the input.
    """
    worse: dict[PluginState, int] = {"ok": 0, "skipped": 1, "failed": 2}
    states: dict[str, PluginState] = {}
    for statuses in stages:
        for status in statuses:
            if worse[status.status] >= worse[states.get(status.id, "ok")]:
                states[status.id] = status.status
    return states


@dataclass(frozen=True)
class _Unmet:
    """A requirement that is not met: the plugin it names and how that one ended.

    ``state`` is ``None`` when no earlier stage recorded the plugin at all.
    """

    plugin_id: str
    state: PluginState | None
    earlier: bool

    @property
    def message(self) -> str:
        """The reason a skipped plugin gets."""
        if self.state is None:
            return f"needs {self.plugin_id}, which has no record in an earlier stage"
        where = " in an earlier stage" if self.earlier else ""
        return f"needs {self.plugin_id}, which {self.state}{where}"

    @property
    def rank(self) -> tuple[int, str]:
        """Failures first, then skips, then missing records; ties by id."""
        order = {"failed": 0, "skipped": 1, None: 2}
        return order[self.state], self.plugin_id


def _unmet(
    plugin: Plugin,
    here: set[str],
    cause: Mapping[str, _Unmet],
    prior: Mapping[str, PluginState],
) -> _Unmet | None:
    """The requirement of ``plugin`` that is not met, root cause first, or ``None``.

    A requirement in this stage that did not end ok stands for the failure it
    goes back to, kept in ``cause``. Any other requirement is met only by an
    ``ok`` record in ``prior``.
    """
    found: list[_Unmet] = []
    for required in plugin.requires:
        if required in here:
            if required in cause:
                found.append(cause[required])
        elif prior.get(required) != "ok":
            found.append(_Unmet(required, prior.get(required), earlier=True))
    return min(found, key=lambda unmet: unmet.rank) if found else None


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
