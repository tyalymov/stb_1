from __future__ import annotations

import logging
from pathlib import Path

from longpole.capture import record
from longpole.errors import UsageError
from longpole.store import Store

log = logging.getLogger(__name__)

MODULE_PROTOCOL = 1
"""Version of the callback line the module writes; raise it when that line changes incompatibly."""

MODULE = Path(__file__).parents[1] / "cmake" / "longpole.cmake"


def capture(
    store: Path,
    index: Path,
    /,
    *,
    label: tuple[str, ...] = (),
    module_protocol: int = MODULE_PROTOCOL,
) -> int:
    """Store what an instrumentation index delivers.

    The CMake module longpole.cmake registers this command as the callback and puts the store
    and the labels on its command line; nobody runs it by hand. One line per stored operation
    goes to standard error, and what could not be stored is a warning. A snippet that is gone
    when capture reads or copies it ends the capture with exit code 1; operations stored before
    it stay.

    Args:
        store: Store to write to.
        index: Index file; CMake appends it to the callback.
        label: Label every operation; may be repeated.
        module_protocol: Protocol of the CMake module that wrote the callback.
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
        log.info("%s: recorded %s (%s)", hook, operation.id, snippets)
    if not recording.stored:
        empty = "empty index, " if recording.listed == 0 else ""
        log.info("%s: %snothing recorded", hook, empty)
    return 0
