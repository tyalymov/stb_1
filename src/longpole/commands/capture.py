"""``longpole capture``: the callback CMake runs at each hook.

CMake calls it with the path of an index file and deletes that index and
every snippet it lists as soon as all callbacks have returned. So this
command copies, through the capture plugins ``--plugins`` selects. The
``core.cmake`` plugin stores the index, the snippets, the files they point
at (CMake's content and trace files), after a configure the File API reply,
and the test listing ``ctest`` gives after a configure and after a build.
The command adds a manifest with what is only knowable now: labels, ccache
counters, and how each plugin went. From the index it takes only what the
copy needs: which files, which tree, which hook; the vendored schema is not
consulted, since a CMake newer than it writes a data minor it forbids and
the data must be stored all the same. It runs no ``cmake`` (the test listing
runs ``ctest``, on a copy of the test files); everything else is derived when
a capture is read. One line on standard error says what was stored.

An index with no snippets, which the ``postCMakeWorkflow`` hook produces
because the per-step hooks consumed everything already, records nothing.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import __version__, env, output
from longpole.commands.cmake_module import MODULE_PROTOCOL
from longpole.commands.options import DEFAULT_PLUGINS, PluginMasks
from longpole.errors import IndexFormatError, UsageError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import Manifest, PluginStatus, new_capture_id
from longpole.plugins import engine
from longpole.plugins.api import CAPTURE, CaptureContext, CaptureHook
from longpole.store import Store

log = logging.getLogger(__name__)


def capture(
    index: Path,
    /,
    *,
    store: Annotated[Path, Parameter(name="--store", help="capture store to write the capture to")],
    plugins: PluginMasks = DEFAULT_PLUGINS,
    label: tuple[str, ...] = (),
    module_protocol: Annotated[
        int | None,
        Parameter(
            name="--module-protocol",
            help="protocol of the CMake module that registered the callback; the module writes it",
        ),
    ] = None,
) -> int:
    """Store the capture an instrumentation index describes; CMake runs this at each hook.

    Copy a CMake instrumentation index, its snippets, the files they point
    at and, after a configure, the File API reply into the store before CMake
    deletes the data; list the tests with ctest after a configure and a build.
    Registered as the callback by 'longpole enable' or by the CMake module
    'longpole cmake-module' prints; either puts the store, the plugin masks and
    the labels on its command line. Rarely capture by hand. One status line
    goes to standard error. When a capture plugin fails, or is skipped because
    a plugin it needs failed, the capture is still stored, with that status in
    its manifest, and the exit code is 1.

    Args:
        index: Index file; CMake appends it to the callback.
        store: Store to write the capture to.
        plugins: Plugins to run, as comma-separated glob masks.
        label: Label the capture; may be repeated.
        module_protocol: Protocol of the CMake module that wrote the callback; absent for 'enable'.

    Raises:
        UsageError: The callback comes from a CMake module of another protocol, which is
            checked first, so nothing is read or stored; a mask is malformed, or the masks
            select no capture plugin.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        FileNotFoundError: The index is already gone.
        IndexFormatError: The index does not say which files to copy.
        OSError: The store cannot be written.
    """
    if module_protocol is not None and module_protocol != MODULE_PROTOCOL:
        raise UsageError(
            f"module protocol {module_protocol} in the callback, this longpole speaks "
            f"{MODULE_PROTOCOL}; nothing recorded: write the module again with "
            "'longpole cmake-module > cmake/longpole.cmake' and configure again"
        )
    chosen = engine.select(plugins, CAPTURE)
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
    statuses: tuple[PluginStatus, ...] = ()

    def fill(directory: Path) -> Manifest:
        nonlocal statuses

        def invoke(plugin: CaptureHook) -> tuple[str, ...]:
            raw = directory / "raw" / plugin.id
            raw.mkdir(parents=True)
            return plugin.capture(
                CaptureContext(
                    index=index,
                    hook=hook,
                    build_dir=build_dir,
                    data_dir=data_dir,
                    snippets=snippet_names,
                    raw_dir=raw,
                )
            )

        statuses = engine.run_stage(CAPTURE, chosen, invoke)
        return Manifest(
            tool_version=__version__,
            hook=hook,
            build_dir=str(build_dir),
            environment=env.collect(build_dir),
            labels=label,
            plugins=statuses,
        )

    directory = Store(store).write(capture_id, fill)
    log.info("stored %s as %s", hook, directory)
    bad = [status for status in statuses if status.status != "ok"]
    if bad:
        output.stderr(
            f"longpole: {hook} recorded as {capture_id}, but "
            + ", ".join(f"{status.id} {status.status}" for status in bad)
        )
        return 1
    count = len(snippet_names)
    output.stderr(
        f"longpole: {hook} recorded as {capture_id}: "
        f"{count} snippet{'s' if count != 1 else ''} (longpole assemble)"
    )
    return 0
