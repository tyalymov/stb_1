"""``longpole disable``: switch the recording off again.

Deletes the query files ``longpole enable`` wrote, so CMake stops writing
snippets and calling the callback. The capture store is left alone: it holds
the captured captures, which stay readable.
"""

from __future__ import annotations

import logging
from pathlib import Path

from longpole import output
from longpole.cmake import fileapi
from longpole.commands.enable import module_records, query_location
from longpole.commands.options import Output
from longpole.errors import UsageError

log = logging.getLogger(__name__)


def disable(build_dir: Path, /, *, output_format: Output = "text") -> int:
    """Switch CMake instrumentation off for a build tree.

    Delete the query files 'longpole enable' wrote, the instrumentation one
    and the File API one. Captured captures stay in the store. Nothing happens,
    and the exit code is 0, when the files are already gone. A tree that the
    CMake module records has no such file: the module registers again at every
    configure, so the command refuses and says how to switch it off.

    Args:
        build_dir: Build tree to stop instrumenting.
        output_format: text, or json for a program.

    Raises:
        UsageError: The CMake module records the tree; configure with -DLONGPOLE=OFF.
        OSError: A file exists but cannot be deleted.
    """
    if module_records(build_dir):
        raise UsageError(
            f"the CMake module records {build_dir}, there is no query file of enable to remove; "
            "configure with -DLONGPOLE=OFF to stop recording"
        )
    query = query_location(build_dir)
    existed = query.exists()
    query.unlink(missing_ok=True)
    fileapi.query_path(build_dir).unlink(missing_ok=True)
    message = f"removed {query}" if existed else f"nothing to remove: {query} does not exist"
    log.info("%s", message)
    output.result({"query": query, "removed": existed}, output_format, text=lambda _: message)
    return 0
