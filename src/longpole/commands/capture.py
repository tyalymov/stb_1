from __future__ import annotations

import logging
from pathlib import Path

from longpole.capture import record
from longpole.errors import LongpoleError
from longpole.store import Store

log = logging.getLogger(__name__)

MODULE_PROTOCOL = 1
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
    and the labels on its command line; nobody runs it by hand. What could not be stored is a
    warning on standard error. A snippet that is gone
    when capture reads or copies it ends the capture with exit code 1; operations stored before
    it stay.

    Args:
        store: Store to write to.
        index: Index file; CMake appends it to the callback.
        label: Label of a configure and what ran on it; may be repeated.
        module_protocol: Protocol of the CMake module that wrote the callback.
    """
    if module_protocol != MODULE_PROTOCOL:
        raise LongpoleError(
            f"module protocol {module_protocol} in the callback, this longpole speaks "
            f"{MODULE_PROTOCOL}; nothing recorded: copy {MODULE} into the project "
            "and configure again"
        )
    for warning in record(index, Store(store), labels=label):
        log.warning("%s", warning)
    return 0
