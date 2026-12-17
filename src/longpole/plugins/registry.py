"""The capture plugins this longpole has, and choosing among them by mask."""

from __future__ import annotations

import logging
from typing import Protocol

from longpole.errors import UsageError
from longpole.plugins import core_cmake
from longpole.plugins.api import CaptureHook, Plugin
from longpole.plugins.masks import parse_masks, select

log = logging.getLogger(__name__)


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
