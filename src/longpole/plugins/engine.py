"""Running the plugins of one stage in dependency order.

Every stage works the same way: the plugins a ``--plugins`` selection chose
are put in one order, the one ``requires`` dictates, and the stage runs the
ones that have its hook. A plugin that needs another one that failed, or was
skipped, in the same stage does not run.
"""

from __future__ import annotations

import heapq
import logging
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any, cast

from longpole.errors import PluginError, UsageError
from longpole.model import PluginState, PluginStatus
from longpole.plugins import registry
from longpole.plugins.api import H, Plugin, Stage, StageSpec
from longpole.plugins.masks import parse_masks
from longpole.plugins.masks import select as select_ids

log = logging.getLogger(__name__)


def select(masks: str, stage: StageSpec[Any], *, closed: bool = True) -> tuple[Plugin, ...]:
    """Load the plugins a ``--plugins`` value chooses and put them in run order.

    The same masks go to every stage of longpole, so a plain mask that
    matches no known plugin (one for a later longpole) is not an error and
    only gets a debug line. The result is the whole selection, including
    plugins without ``stage``'s hook, since those still satisfy ``requires``.
    Only the chosen plugins are imported. With ``closed=False`` a plugin may
    require ids outside the selection, which :func:`run_stage` then treats as
    having not run; the export stage uses it, since its plugins require
    analyzers whose outcome the report already records.

    Raises:
        UsageError: A mask is malformed, or no chosen plugin has the stage's hook.
        PluginError: A chosen plugin cannot be loaded, or the requirements
            cannot be met (see :func:`order` and :func:`longpole.plugins.registry.load`).
    """
    parsed = parse_masks(masks)
    known = registry.available()
    for mask in parsed:
        if not mask.startswith("-") and not select_ids([mask], known):
            log.debug("--plugins %s matches no known plugin", mask)
    chosen = select_ids(parsed, known)
    plugins = tuple(registry.load(known[plugin_id]) for plugin_id in chosen)
    ordered = order(plugins, installed=known, closed=closed)
    if not any(isinstance(plugin, stage.hook) for plugin in ordered):
        raise UsageError(
            f"--plugins {masks!r} selects no {stage.name} plugin; known plugins: {', '.join(known)}"
        )
    return ordered


def order(
    plugins: Sequence[Plugin], *, installed: Collection[str] = (), closed: bool = True
) -> tuple[Plugin, ...]:
    """Put a selection in run order: required plugins first, ties by id.

    With ``closed=False`` requirements outside the selection are allowed and
    ignored for the order.

    ``installed`` holds the ids of plugins that exist but are not selected,
    only so the error can say that a missing requirement is there to select.

    Raises:
        PluginError: Two plugins share an id, a plugin requires one that is not
            in the selection (unless ``closed`` is false), or the requirements
            form a cycle.
    """
    by_id = {plugin.id: plugin for plugin in plugins}
    if len(by_id) < len(plugins):
        twice = sorted({p.id for p in plugins if [q.id for q in plugins].count(p.id) > 1})
        raise PluginError(f"plugin id {', '.join(twice)} is given more than once")
    for plugin in plugins:
        for required in plugin.requires:
            if required not in by_id and closed:
                where = "installed but not selected" if required in installed else "not installed"
                raise PluginError(
                    f"plugin {plugin.id} requires {required}, which is {where}; "
                    f"select it in --plugins"
                )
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
    gets the plugin as its hook and returns warnings; raising marks the
    plugin failed, since one plugin failing must not stop the others or lose
    what the stage already wrote. A plugin is skipped when any plugin it
    requires, directly or not, did not end ``ok``, here or in an earlier stage
    (``prior`` maps plugin ids to how they ended there). A hook that returns
    anything but a tuple of strings has failed. Plugins without the hook get
    no status. ``on_failure`` is called with the id of a plugin that failed,
    before the next plugin runs, so a stage can undo what the plugin had
    written and later plugins never build on it.
    """
    by_id = {plugin.id: plugin for plugin in plugins}
    outcome: dict[str, PluginState] = dict(prior)
    ran: set[str] = set()
    statuses: list[PluginStatus] = []
    for plugin in plugins:
        if not isinstance(plugin, stage.hook):
            continue
        hook = cast("H", plugin)
        blocker = _blocker(plugin, by_id, outcome)
        started = time.monotonic()
        warnings: tuple[str, ...] = ()
        message: str | None = None
        state: PluginState = "ok"
        if blocker is not None:
            state = "skipped"
            if blocker in outcome:
                where = "" if blocker in ran else " in an earlier stage"
                message = f"needs {blocker}, which {outcome[blocker]}{where}"
            else:
                message = f"needs {blocker}, which has no record"
        else:
            try:
                warnings = _checked(stage.name, invoke(hook))
            except (Exception, SystemExit) as exc:  # a plugin failing is data for the report
                state = "failed"
                message = f"{type(exc).__name__}: {exc}"
            if state == "failed" and on_failure is not None:
                on_failure(plugin.id)
        outcome[plugin.id] = state
        ran.add(plugin.id)
        for warning in warnings:
            log.warning("%s: %s", plugin.id, warning)
        if state != "ok":
            log.error("%s %s in %s: %s", plugin.id, state, stage.name, message)
        statuses.append(
            PluginStatus(
                id=plugin.id,
                version=plugin.version,
                status=state,
                elapsed_ms=round((time.monotonic() - started) * 1000),
                message=message,
                warnings=warnings,
            )
        )
    return tuple(statuses)


def prior_states(
    stages: Sequence[tuple[StageSpec[Any], Sequence[PluginStatus]]], plugins: Sequence[Plugin]
) -> dict[str, PluginState]:
    """How each selected plugin ended in the earlier stages, for ``run_stage(prior=...)``.

    ``stages`` pairs each earlier stage with the statuses its file recorded.
    A plugin with that stage's hook and no status there did not run in it, for
    instance because ``--plugins`` left it out, and counts as skipped. A plugin
    that ended differently in two stages gets the worse outcome: failed, then
    skipped, then ok. Plugins that ended ok are listed too, so a stage can tell
    a requirement that ran from one that is not in any record.
    """
    worse: dict[PluginState, int] = {"ok": 0, "skipped": 1, "failed": 2}
    states: dict[str, PluginState] = {}

    def note(plugin_id: str, state: PluginState) -> None:
        states.setdefault(plugin_id, "ok")
        if worse[state] > worse[states.get(plugin_id, "ok")]:
            states[plugin_id] = state

    for stage, statuses in stages:
        recorded: dict[str, PluginState] = {s.id: s.status for s in statuses}
        for plugin_id, state in recorded.items():
            note(plugin_id, state)
        for plugin in plugins:
            if isinstance(plugin, stage.hook) and plugin.id not in recorded:
                note(plugin.id, "skipped")
    return states


def _blocker(
    plugin: Plugin, by_id: dict[str, Plugin], outcome: dict[str, PluginState]
) -> str | None:
    """What ``plugin`` requires, directly or not, that did not end ok: failed ones first, by id."""
    seen: set[str] = set()
    pending = list(plugin.requires)
    while pending:
        required = pending.pop()
        if required in seen:
            continue
        seen.add(required)
        if required in by_id:
            pending.extend(by_id[required].requires)

    def state(plugin_id: str) -> PluginState:
        # Outside the selection it never ran here, unless an earlier stage recorded how it ended.
        return outcome.get(plugin_id, "ok" if plugin_id in by_id else "skipped")

    bad = sorted((r for r in seen if state(r) != "ok"), key=lambda r: (state(r) != "failed", r))
    return bad[0] if bad else None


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
