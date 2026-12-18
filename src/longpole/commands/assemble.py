"""``longpole assemble``: turn the captures of one pass into ``runs/<id>/run.json``.

A run is the unit every later stage reads. Without references the command
takes the newest capture of each kind (configure, build, test, install) in the
store's one build tree. ``--capture`` names captures instead; they win for
their kinds and the other kinds come from the same tree. Several trees, two
captures of one kind and a capture that cannot be a session are refused before
anything is written. An empty store gives an empty run with a warning, so a
chain of ``assemble``, ``analyze`` and ``export`` still ends in a report.
The run id goes to standard output, so a script can pass it on.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from longpole import output
from longpole.assemble import assemble_run, select_captures
from longpole.commands.options import DEFAULT_PLUGIN_MASKS, DEFAULT_STORE, PluginMasks, StorePath
from longpole.errors import UsageError
from longpole.plugins import engine
from longpole.plugins.api import ASSEMBLE
from longpole.store import CaptureSummary, Store

log = logging.getLogger(__name__)


def assemble(
    *,
    store: StorePath = DEFAULT_STORE,
    capture: tuple[str, ...] = (),
    repo_root: Path | None = None,
    plugins: PluginMasks = DEFAULT_PLUGIN_MASKS,
) -> int:
    """Assemble the captures of one pass over a build tree into a run.

    Pick the newest capture of each kind in the store's build tree, let the
    assemble plugins read them and write the run to runs/<id>/run.json. The run
    id goes to standard output and one status line to standard error. When an
    assemble plugin fails the run is still written, without that plugin's
    part, and the exit code is 1.

    Args:
        store: Store to read the captures from and write the run to.
        capture: Capture to use instead of the newest of its kind: id or prefix,
            latest, latest~N or label:<name>. The capture must be in the store.
            May be repeated.
        repo_root: Directory that source paths in the run are relative to; must contain
            the source directory CMake reported (default: that source directory).
        plugins: Plugins to run, as comma-separated glob masks.

    Raises:
        UsageError: A mask is malformed, the masks select no assemble plugin,
            the repo root does not contain the source directory, the store holds several
            build trees, a capture named is outside the store, or the captures named
            cannot make one run.
        UnknownReferenceError: A reference names no single capture.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        OSError: The store cannot be written.
    """
    chosen = engine.select(plugins, ASSEMBLE)
    where = Store(store)
    explicit = [CaptureSummary.read(_stored(where, ref)) for ref in capture]
    selection = select_captures(where.summaries(), explicit)
    run = assemble_run(where, selection, chosen, repo_root=repo_root, now=datetime.now(UTC))
    where.write_run(run)
    output.stdout(run.run.id)
    kinds = ", ".join(f"{kind} {summary.capture_id}" for kind, summary in selection.captures)
    count = len(run.warnings)
    output.stderr(
        f"longpole: run {run.run.id} from {kinds or f'no captures in {store}'}; "
        f"{count} warning{'s' if count != 1 else ''}"
    )
    bad = [status for status in run.plugins if status.status != "ok"]
    for status in bad:
        output.stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if bad else 0


def _stored(store: Store, ref: str) -> Path:
    """The capture directory ``ref`` names, which must lie in the store.

    A run points into the store's captures by id, so a directory elsewhere
    could not be found again.

    Raises:
        UnknownReferenceError: ``ref`` names no single capture.
        UsageError: ``ref`` is a directory outside ``<store>/captures``.
    """
    directory = store.resolve(ref)
    if directory.resolve().parent != store.captures_dir.resolve():
        raise UsageError(f"--capture {ref}: a capture must be in the store {store.root}")
    return directory
