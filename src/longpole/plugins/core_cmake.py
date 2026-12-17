"""The ``core.cmake`` plugin's share of a capture: CMake's own files, copied unchanged.

Everything CMake wrote for one index goes under
``<capture>/raw/core.cmake/``: the index, every snippet it listed (mirroring
CMake's data directory, with the content and trace files they point at) and,
after a configure, the File API reply. The helpers here name those places,
so the writer and the readers cannot disagree about the layout.
"""

from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath

from longpole import __version__
from longpole.cmake import fileapi, tooling
from longpole.errors import CMakeToolError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.plugins.api import PLUGIN_API_VERSION, CaptureContext

ID = "core.cmake"

_LISTING_HOOKS = ("postGenerate", "postCMakeBuild")
"""Hooks after which the tests can be listed: once configured, and once built."""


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


def ctest_path(raw: Path) -> Path:
    """The test listing ``ctest --show-only`` gave, existing or not."""
    return raw / "ctest.json"


def copy_index(
    index: Path, source_data: Path, raw: Path, *, snippets: tuple[str, ...]
) -> tuple[str, ...]:
    """Copy an index and what it lists into ``raw``.

    What it lists is the ``snippets`` named, then each file the snippets or the index
    point at: ``cmakeContent`` and ``traceFile`` of a snippet, ``trace`` of
    the index. They are copied once each, to the same relative path under
    ``data/``. ``source_data`` is CMake's data directory, the place all those
    paths are relative to; ``raw`` is created if needed. Files are copied,
    not moved: CMake deletes the originals itself once the callback returns.
    Returns warnings, one per referenced file that is missing or points
    outside the data directory; the capture is usable without it.

    Raises:
        FileNotFoundError: The index or a snippet is missing.
        FieldError: The index is not a JSON object or its ``trace`` is not a string.
        ValueError: A snippet name is absolute or climbs out with ``..``.
        OSError: A file cannot be copied.
    """
    trace = Fields(load_object(index)).optional_string("trace")
    target = data_dir(raw)
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(index, index_path(raw))
    warnings: list[str] = []
    referenced: dict[str, None] = {}  # ordered set: one copy per file, warnings stay in order
    for name in snippets:
        if not _inside_data_dir(name):
            raise ValueError(f"snippet {name!r} is not inside the data directory")
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_data / name, destination)
        try:
            snippet = Fields(load_object(destination))
            for key in ("cmakeContent", "traceFile"):
                path = snippet.optional_string(key)
                if path is not None:
                    referenced[path] = None
        except FieldError as exc:
            warnings.append(f"{name}: cannot look for the files it references: {exc}")
    if trace is not None:
        referenced[trace] = None
    for path in referenced:
        warning = _copy_referenced(source_data, target, path)
        if warning is not None:
            warnings.append(warning)
    return tuple(warnings)


def copy_reply(source_reply: Path, raw: Path) -> None:
    """Copy a File API reply directory into ``raw``.

    Raises:
        OSError: A file cannot be copied.
    """
    shutil.copytree(source_reply, reply_dir(raw), dirs_exist_ok=True)


def _inside_data_dir(path: str) -> bool:
    """Whether a path from CMake's data stays under the data directory: relative, no ``..``."""
    parts = PurePosixPath(path)
    return not parts.is_absolute() and ".." not in parts.parts


def _copy_referenced(source_data: Path, target: Path, path: str) -> str | None:
    """Copy one file a snippet or the index points at; the warning says why not.

    Paths in CMake's data are relative to its data directory. An absolute
    path or one climbing out of it is not copied: the capture must not read
    from or write to places the data directory does not own.
    """
    if not _inside_data_dir(path):
        return f"{path}: not inside the data directory, not copied"
    source = source_data / path
    if not source.is_file():
        return f"{path}: referenced but missing, not copied"
    (target / path).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target / path)
    return None


class CMakeCapture:
    """Capture plugin that stores CMake's own files: index, snippets and File API reply.

    Attributes:
        id: Plugin id, the directory name under ``raw/``.
        version: Version that wrote a capture; longpole's own.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ()

    def capture(self, ctx: CaptureContext) -> tuple[str, ...]:
        """Copy the index, its snippets and, at ``postGenerate``, the File API reply.

        After a configure and after a build the tests are listed too, into
        ``ctest.json``. That is a warning, not a failure, when ``ctest``
        cannot be run: the steps are worth more than the listing.

        Raises:
            FileNotFoundError: The index or a snippet it lists is missing.
            OSError: A file cannot be copied.
        """
        # The reply is rewritten by every generate, so the copy taken right after
        # one describes the tree every build until the next configure runs on.
        reply = fileapi.reply_dir(ctx.build_dir)
        warnings = copy_index(ctx.index, ctx.data_dir, ctx.raw_dir, snippets=ctx.snippets)
        if ctx.hook == "postGenerate" and reply.is_dir():
            copy_reply(reply, ctx.raw_dir)
        if ctx.hook in _LISTING_HOOKS:
            warnings += _list_tests(ctx)
        return warnings


def _list_tests(ctx: CaptureContext) -> tuple[str, ...]:
    """Write ``ctest.json`` for the build tree; the warning says why it is missing.

    Before a build, a test whose executable does not exist yet has no
    command in the listing, so the listing is taken again after the build.
    """
    ctest = tooling.read_cache(ctx.build_dir).ctest_command
    if ctest is None:
        return ("tests not listed: the build cache names no ctest",)
    try:
        listing = tooling.ctest_show_only(ctest, ctx.build_dir)
    except CMakeToolError as exc:
        return (f"tests not listed: ctest --show-only failed: {exc}",)
    ctest_path(ctx.raw_dir).write_text(listing, encoding="utf-8")
    return ()


PLUGIN = CMakeCapture()
