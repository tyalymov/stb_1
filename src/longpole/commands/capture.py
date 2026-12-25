"""``longpole capture``: the callback CMake runs at each hook.

CMake calls it with the store, which the callback line names, and the path of
an index file, which CMake appends. For a tree in ``/src/app/build``, the
module's defaults and ``-DLONGPOLE_LABELS=sha:3f2a91c``, CMake runs:

    /opt/venv/bin/longpole capture --module-protocol 1 --label=sha:3f2a91c
        /src/app/build/.longpole
        /src/app/build/.cmake/instrumentation/v1/data/index/index-2026-12-25T21-00-36-0620.json

That is one command line, wrapped here. CMake deletes that index and every
snippet it lists as soon as all callbacks have returned. So this command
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

from longpole import output
from longpole.capture import record
from longpole.errors import UsageError
from longpole.store import Store

log = logging.getLogger(__name__)

MODULE_PROTOCOL = 1
"""Version of the callback line the module writes; raise it when that line changes incompatibly."""

MODULE = Path(__file__).parents[1] / "cmake" / "longpole.cmake"
"""The CMake module of this longpole, the file a project copies."""


def capture(
    store: Path,
    index: Path,
    /,
    *,
    label: tuple[str, ...] = (),
    module_protocol: int = MODULE_PROTOCOL,
) -> int:
    """Store what an instrumentation index delivers; CMake runs this at each hook.

    Split the snippets of a CMake instrumentation index into a configure, builds,
    test runs and installs, and copy each into the store under the configure that
    generated the build system, with the files the snippets point at, the File API
    reply after a configure and the tests ctest lists after a configure and a
    build. Registered as the callback by the CMake module longpole.cmake, which
    puts the store and the labels on its command line. Rarely
    capture by hand. One line per stored operation goes to standard error. What
    could not be stored, such as a missing trace file or a build of a tree
    configured before recording started, is a warning. A snippet that is already
    gone ends the capture with exit code 1 before anything is stored. A snippet
    that vanishes while it is copied also ends it with exit code 1, and the
    operations stored before it stay.

    Args:
        store: Store to write to.
        index: Index file; CMake appends it to the callback.
        label: Label every operation; may be repeated.
        module_protocol: Protocol of the CMake module that wrote the callback.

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
    if module_protocol != MODULE_PROTOCOL:
        raise UsageError(
            f"module protocol {module_protocol} in the callback, this longpole speaks "
            f"{MODULE_PROTOCOL}; nothing recorded: copy {MODULE} into the project "
            "and configure again"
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
