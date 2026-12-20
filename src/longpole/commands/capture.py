"""``longpole capture``: the callback CMake runs at each hook.

CMake calls it with the path of an index file and deletes that index and
every snippet it lists as soon as all callbacks have returned. So this command
stores (:func:`longpole.capture.record`): it splits the snippets into
operations and copies each one, unchanged, under its configure key, with the
files they point at, the File API reply and the test listing ``ctest`` gives.
From the index it takes only what that needs; the vendored schema is not
consulted, since a CMake newer than it writes a data minor it forbids and the
data must be stored all the same. It runs no ``cmake`` (the test listing runs
``ctest``, on a copy of the test files). One line per stored operation goes to
standard error, and one per warning.

An index with no snippets, which the ``postCMakeWorkflow`` hook produces
because the per-step hooks consumed everything already, records nothing.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import output
from longpole.capture import record
from longpole.commands.cmake_module import MODULE_PROTOCOL
from longpole.errors import UsageError
from longpole.store import Store

log = logging.getLogger(__name__)


def capture(
    index: Path,
    /,
    *,
    store: Annotated[Path, Parameter(name="--store", help="store to write to")],
    label: tuple[str, ...] = (),
    module_protocol: Annotated[
        int | None,
        Parameter(
            name="--module-protocol",
            help="protocol of the CMake module that registered the callback; the module writes it",
        ),
    ] = None,
) -> int:
    """Store what an instrumentation index delivers; CMake runs this at each hook.

    Split the snippets of a CMake instrumentation index into a configure, builds,
    test runs and installs, and copy each into the store under the configure that
    generated the build system, with the files the snippets point at, the File API
    reply after a configure and the tests ctest lists after a configure and a
    build. Registered as the callback by 'longpole enable' or by the CMake module
    'longpole cmake-module' prints; either puts the store and the labels on its
    command line. Rarely capture by hand. One line per stored operation goes to
    standard error. What could not be stored, such as a missing trace file or a
    build of a tree configured before recording started, is a warning. A snippet
    that is already gone ends the capture with exit code 1 before anything is
    stored. A snippet that vanishes while it is copied also ends it with exit
    code 1, and the operations stored before it stay.

    Args:
        index: Index file; CMake appends it to the callback.
        store: Store to write to.
        label: Label every operation; may be repeated.
        module_protocol: Protocol of the CMake module that wrote the callback; absent for 'enable'.

    Raises:
        UsageError: The callback comes from a CMake module of another protocol, which is
            checked first, so nothing is read or stored.
        FileNotFoundError: The index or a snippet it lists is already gone, and nothing
            is stored; or a snippet vanished while it was copied, and the operations
            stored before it stay.
        IndexFormatError: The index does not say which files to copy; nothing is stored.
        ValueError: A snippet name points outside CMake's data directory; nothing is stored.
        OSError: The store cannot be written.
    """
    if module_protocol is not None and module_protocol != MODULE_PROTOCOL:
        raise UsageError(
            f"module protocol {module_protocol} in the callback, this longpole speaks "
            f"{MODULE_PROTOCOL}; nothing recorded: write the module again with "
            "'longpole cmake-module' and configure again"
        )
    recording = record(index, Store(store), labels=label)
    hook = recording.hook
    for warning in recording.warnings:
        log.warning("%s: %s", hook, warning)
    for operation in recording.stored:
        count = len(operation.snippet_paths())
        snippets = f"{count} snippet{'s' if count != 1 else ''}"
        output.stderr(f"longpole: {hook}: recorded {operation.id} ({snippets})")
    if not recording.stored:
        empty = "empty index, " if recording.listed == 0 else ""
        output.stderr(f"longpole: {hook}: {empty}nothing recorded")
    return 0
