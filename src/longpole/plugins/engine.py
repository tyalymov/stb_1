"""Choosing the plugins.

:func:`select` loads the plugins a ``--plugins`` value chooses, in id order;
``report`` runs them in that order.
"""

from __future__ import annotations

import logging

from longpole.errors import UsageError
from longpole.plugins import registry
from longpole.plugins.api import Plugin
from longpole.plugins.masks import parse_masks
from longpole.plugins.masks import select as select_ids

log = logging.getLogger(__name__)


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
            :func:`longpole.plugins.registry.load`).
    """
    parsed = parse_masks(masks)
    known = registry.available()
    ids = list(known)
    for mask in parsed:
        pattern = mask.removeprefix("-")
        # "*" or "c*" also match the core, but they choose plugins too.
        names_core = select_ids([pattern], ["core"]) and not select_ids([pattern], ids)
        if registry.is_core(pattern) or names_core:
            raise UsageError(
                f"--plugins {masks!r}: mask {mask!r} matches only ids reserved for the core "
                "(core, core.*); --plugins chooses only plugins outside the core"
            )
    for mask in parsed:
        if not mask.startswith("-") and not select_ids([mask], ids):
            log.debug("--plugins %s matches no known plugin", mask)
    return tuple(registry.load(known[plugin_id]) for plugin_id in select_ids(parsed, ids))
