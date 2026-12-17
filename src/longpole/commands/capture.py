"""``longpole capture``: the callback CMake runs at each hook.

CMake calls it with the path of an index file and deletes that index and
every snippet it lists as soon as all callbacks have returned. So this
command copies: the index, the snippets and, after a configure, the File
API reply (the ``core.cmake`` files), plus a manifest with what is only
knowable now (labels, ccache counters). From the index it takes only what the copy
needs: which files, which tree, which hook; the vendored schema is not
consulted, since a CMake newer than it writes a data minor it forbids and
the data must be stored all the same. It runs no ``cmake``; everything else
is derived when a capture is read. One line on standard error says what was
stored.

An index with no snippets, which the ``postCMakeWorkflow`` hook produces
because the per-step hooks consumed everything already, records nothing.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import __version__, env, output
from longpole.commands.options import DEFAULT_PLUGINS, PluginMasks
from longpole.errors import IndexFormatError, UsageError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import Manifest, PluginState, PluginStatus, new_capture_id
from longpole.plugins import core_cmake
from longpole.plugins.api import CaptureContext
from longpole.plugins.core_cmake import CMakeCapture
from longpole.plugins.masks import parse_masks, select
from longpole.store import Store

log = logging.getLogger(__name__)


def capture(
    index: Path,
    /,
    *,
    store: Annotated[Path, Parameter(name="--store", help="capture store to write the capture to")],
    plugins: PluginMasks = DEFAULT_PLUGINS,
    label: tuple[str, ...] = (),
) -> int:
    """Store the capture an instrumentation index describes; CMake runs this at each hook.

    Copy a CMake instrumentation index, its snippets and, after a configure,
    the File API reply into the store before CMake deletes the data.
    Registered as the callback by 'longpole enable', which puts the store
    and the labels on its command line; rarely capture by hand. One status line
    goes to standard error. When a capture plugin fails the capture is still
    stored, with that plugin marked failed in its manifest, and the exit code is 1.

    Args:
        index: Index file; CMake appends it to the callback.
        store: Store to write the capture to.
        plugins: Capture plugins to run, as glob masks.
        label: Label the capture; may be repeated.

    Raises:
        UsageError: A mask is malformed, or the masks select no capture plugin.
        FileNotFoundError: The index is already gone.
        IndexFormatError: The index does not say which files to copy.
        OSError: The store cannot be written.
    """
    chosen = _select_capture_plugins(plugins)
    try:
        document = load_object(index)
        fields = Fields(document)
        hook = fields.string("hook")
        build_dir = Path(fields.string("buildDir")).resolve()
        data_dir = Path(fields.string("dataDir"))
        snippet_names = fields.strings("snippets")
    except FieldError as exc:
        raise IndexFormatError(f"index file {index}: {exc}; nothing to copy") from exc

    if not snippet_names:
        output.stderr(f"longpole: {hook}: empty index, nothing recorded")
        return 0

    capture_id = new_capture_id(datetime.now(UTC))
    statuses: list[PluginStatus] = []

    def fill(directory: Path) -> Manifest:
        raw = core_cmake.raw_dir(directory)
        raw.mkdir(parents=True)
        ctx = CaptureContext(
            index=index,
            hook=hook,
            build_dir=build_dir,
            data_dir=data_dir,
            snippets=snippet_names,
            raw_dir=raw,
        )
        statuses.extend(_run_plugin(plugin, ctx) for plugin in chosen)
        return Manifest(
            tool_version=__version__,
            hook=hook,
            build_dir=str(build_dir),
            environment=env.collect(build_dir),
            labels=label,
            plugins=tuple(statuses),
        )

    directory = Store(store).write(capture_id, fill)
    log.info("stored %s as %s", hook, directory)
    failed = [status for status in statuses if status.status == "failed"]
    for status in failed:
        log.error("%s failed: %s", status.id, status.message)
    if failed:
        output.stderr(
            f"longpole: {hook} recorded as {capture_id}, but "
            f"{', '.join(status.id for status in failed)} failed"
        )
        return 1
    count = len(snippet_names)
    output.stderr(
        f"longpole: {hook} recorded as {capture_id}: "
        f"{count} snippet{'s' if count != 1 else ''} (longpole analyze)"
    )
    return 0


def _select_capture_plugins(masks: str) -> list[CMakeCapture]:
    """The capture plugins the masks choose; today the only one there is is ``core.cmake``.

    A plain mask that matches nothing, such as a plugin of a later longpole,
    is a warning: the callback is written once and may outlive this version.

    Raises:
        UsageError: A mask is malformed, or no capture plugin is chosen.
    """
    parsed = parse_masks(masks)
    available = {core_cmake.PLUGIN.id: core_cmake.PLUGIN}
    for mask in parsed:
        if not mask.startswith("-") and not select([mask], available):
            log.warning("--plugins %s: no capture plugin matches it", mask)
    chosen = select(parsed, available)
    if not chosen:
        raise UsageError(
            f"--plugins {masks!r} selects no capture plugin; this longpole has only core.cmake"
        )
    return [available[plugin_id] for plugin_id in chosen]


def _run_plugin(plugin: CMakeCapture, ctx: CaptureContext) -> PluginStatus:
    """Run one capture plugin and record how it went.

    Any exception is the plugin failing, not the callback: the capture is
    stored with that status, since CMake deletes its data the moment the
    callback returns and a half capture still says what went wrong.
    """
    started = time.monotonic()
    warnings: tuple[str, ...] = ()
    message: str | None = None
    state: PluginState = "ok"
    try:
        warnings = plugin.capture(ctx)
    except Exception as exc:  # the plugin failing is data for the manifest, not a crash
        state = "failed"
        message = f"{type(exc).__name__}: {exc}"
    for warning in warnings:
        log.warning("%s: %s", plugin.id, warning)
    return PluginStatus(
        id=plugin.id,
        version=plugin.version,
        status=state,
        elapsed_ms=round((time.monotonic() - started) * 1000),
        message=message,
        warnings=warnings,
    )
