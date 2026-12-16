"""The ``core.cmake`` plugin's share of a capture: CMake's own files, copied unchanged.

Everything CMake wrote for one index goes under
``<capture>/raw/core.cmake/``: the index, every snippet it listed (mirroring
CMake's data directory) and, after a configure, the File API reply. The
helpers here name those places, so the writer and the readers cannot
disagree about the layout.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from longpole.jsonfields import Fields, load_object

ID = "core.cmake"


def raw_dir(capture: Path) -> Path:
    """Where a capture directory keeps this plugin's files."""
    return capture / "raw" / ID


def index_path(raw: Path) -> Path:
    """The copy of CMake's index."""
    return raw / "index.json"


def data_dir(raw: Path) -> Path:
    """The copy of CMake's data directory: the snippets, at the paths the index names."""
    return raw / "data"


def reply_dir(raw: Path) -> Path:
    """The copy of the File API reply, existing or not."""
    return raw / "fileapi"


def copy_index(
    index: Path, source_data: Path, raw: Path, *, source_reply: Path | None
) -> tuple[str, ...]:
    """Copy an index, the snippets it lists and, if given, the File API reply into ``raw``.

    ``source_data`` is where CMake's data directory is, the place the index's
    snippet names are relative to; ``raw`` is created if needed. Files are
    copied, not moved: CMake deletes the originals itself once the callback
    returns. Returns warnings, one per file that could not be copied but
    whose absence leaves the capture usable.

    Raises:
        FileNotFoundError: The index or a snippet it lists is missing.
        FieldError: The index has no list of snippets.
        OSError: A file cannot be copied.
    """
    names = Fields(load_object(index)).strings("snippets")
    data_dir(raw).mkdir(parents=True, exist_ok=True)
    shutil.copy2(index, index_path(raw))
    for name in names:
        destination = data_dir(raw) / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_data / name, destination)
    if source_reply is not None:
        shutil.copytree(source_reply, reply_dir(raw), dirs_exist_ok=True)
    return ()
