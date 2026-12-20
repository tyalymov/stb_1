"""``longpole assemble``: turn the operations of one pass into ``runs/<id>/run.json``.

A run is the unit every later stage reads. It is made of one build, the
configure of its key, and the newest test run and install of the key that
started after the build and before the next build of the key. Without
``--build`` the build is the newest one in the store. A store without a build
gives an empty run with a warning, so a chain of ``assemble``, ``analyze`` and
``export`` still ends in a report. The run id goes to standard output, so a
script can pass it on.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from longpole import output
from longpole.assemble import assemble_run, select_pass
from longpole.commands.options import DEFAULT_PLUGIN_MASKS, DEFAULT_STORE, PluginMasks, StorePath
from longpole.plugins import engine
from longpole.plugins.api import ASSEMBLE
from longpole.store import Store

log = logging.getLogger(__name__)


def assemble(
    *,
    store: StorePath = DEFAULT_STORE,
    build: str | None = None,
    repo_root: Path | None = None,
    plugins: PluginMasks = DEFAULT_PLUGIN_MASKS,
) -> int:
    """Assemble a build and the operations that belong with it into a run.

    Take the newest build in the store, the configure of its configure key and the
    test run and install that followed it, let the assemble plugins read them and
    write the run to runs/<id>/run.json. The run id goes to standard output and one
    status line to standard error. When an assemble plugin fails the run is still
    written, without that plugin's part, and the exit code is 1.

    Args:
        store: Store to read the operations from and write the run to.
        build: Build to use instead of the newest: a prefix of its name, latest,
            latest~N or label:<name>.
        repo_root: Directory that source paths in the run are relative to; must contain
            the source directory CMake reported (default: that source directory).
        plugins: Plugins to run, as comma-separated glob masks.

    Raises:
        UsageError: A mask is malformed, the masks select no assemble plugin, or the
            repo root does not contain the source directory.
        UnknownReferenceError: ``--build`` names no single build.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        StoreFormatError: A manifest of the pass is malformed.
        OSError: The store cannot be written.
    """
    chosen = engine.select(plugins, ASSEMBLE)
    where = Store(store)
    selection = select_pass(where, build or "latest")
    run = assemble_run(where, selection, chosen, repo_root=repo_root, now=datetime.now(UTC))
    where.write_run(run)
    output.stdout(run.run.id)
    kinds = ", ".join(f"{kind} {operation.id}" for kind, operation in selection.operations)
    count = len(run.warnings)
    output.stderr(
        f"longpole: run {run.run.id} from {kinds or f'no build in {store}'}; "
        f"{count} warning{'s' if count != 1 else ''}"
    )
    bad = [status for status in run.plugins if status.status != "ok"]
    for status in bad:
        output.stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if bad else 0
