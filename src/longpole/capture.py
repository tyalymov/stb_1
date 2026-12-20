"""Storing what CMake wrote for one index, before CMake deletes it.

Everything goes under ``<capture>/raw/core.cmake/``: the index, every
snippet it listed (mirroring CMake's data directory, with the content and
trace files they point at), after a configure the File API reply, and after
a configure or a build the test listing. The helpers here name those places,
so the writer and the readers cannot disagree about the layout.

:func:`split` decides which operation each snippet of an index belongs to: a
configure, a build, a test run, an install, or ``other`` for a role longpole
does not know.
"""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from longpole.cmake import fileapi, tooling
from longpole.errors import CMakeToolError
from longpole.jsonfields import FieldError, Fields, load_object

if TYPE_CHECKING:
    # store imports dump, which imports this module: a runtime import would be circular.
    from longpole.store import OperationKind

_LISTING_HOOKS = ("postGenerate", "postCMakeBuild")
"""Hooks after which the tests can be listed: once configured, and once built."""

_HEAD_KIND: Final[Mapping[str, OperationKind]] = {
    "cmakeBuild": "build",
    "build": "build",
    "ctest": "test",
    "cmakeInstall": "install",
}
"""Roles that start an operation, and the kind of that operation."""

_BUILD_HEADS: Final = frozenset({"cmakeBuild", "build"})

_MEMBER_HEADS: Final[Mapping[str, frozenset[str]]] = {
    "compile": _BUILD_HEADS,
    "link": _BUILD_HEADS,
    "custom": _BUILD_HEADS,
    "test": frozenset({"ctest"}),
    "install": frozenset({"cmakeInstall"}),
}
"""Roles that join a head's operation, and the head roles that can hold them."""

_CONFIGURE_ROLES: Final = frozenset({"configure", "generate"})


@dataclass(frozen=True, kw_only=True)
class Snippet:
    """What splitting and storing need from one snippet file of an index.

    Attributes:
        name: Path of the file relative to CMake's data directory, as the index lists it.
        role: The snippet's ``role``.
        start_ms: ``timeStart``, milliseconds since the epoch on CMake's clock.
        duration_ms: ``duration`` in milliseconds.
        content: ``cmakeContent``, the content file of the configure that generated the build
            system, or ``None`` when the snippet has none (every ``test`` snippet, and every
            snippet of a tree configured before recording started).
        trace_file: ``traceFile``, a compile trace relative to the data directory, or ``None``.
    """

    name: str
    role: str
    start_ms: int
    duration_ms: int
    content: str | None
    trace_file: str | None


@dataclass(frozen=True, kw_only=True)
class NewOperation:
    """One operation found in an index, not stored yet.

    Attributes:
        kind: What the operation is; also the folder it goes to.
        content: The content file that ties the operation to its configure key.
        start_ms: When it started: its head's ``timeStart``, or for a configure and ``other``
            the earliest of its snippets.
        snippets: Every snippet of the operation, by start, then name.
    """

    kind: OperationKind
    content: str
    start_ms: int
    snippets: tuple[Snippet, ...]


def split(snippets: Sequence[Snippet]) -> tuple[tuple[NewOperation, ...], tuple[str, ...]]:
    """Group the snippets of one index into operations, ordered by start, then kind.

    A configure is all ``configure`` and ``generate`` snippets that name one content file. A
    build, test run or install is a head snippet plus each member whose start lies in the
    head's ``[timeStart, timeStart + duration]``. Snippets of a role this module does not know
    form one ``other`` operation per content file. An index may hold operations of several
    configures; each carries its own content file. Returns the operations and one warning for
    each kind of loss: members no head holds, operations that name no content file, unknown
    roles.
    """
    heads = [snippet for snippet in snippets if snippet.role in _HEAD_KIND]
    by_head: list[list[Snippet]] = [[head] for head in heads]
    by_content: dict[tuple[OperationKind, str | None], list[Snippet]] = {}
    orphans: list[Snippet] = []
    for snippet in snippets:
        if snippet.role in _HEAD_KIND:
            continue
        if snippet.role in _MEMBER_HEADS:
            holder = _holder(snippet, heads)
            if holder is None:
                orphans.append(snippet)
            else:
                by_head[holder].append(snippet)
            continue
        kind: OperationKind = "configure" if snippet.role in _CONFIGURE_ROLES else "other"
        by_content.setdefault((kind, snippet.content), []).append(snippet)

    # A head comes first in its group, and a group by content shares one content file.
    groups: list[tuple[OperationKind, list[Snippet]]] = [
        (_HEAD_KIND[group[0].role], group) for group in by_head
    ]
    groups.extend((kind, group) for (kind, _), group in by_content.items())
    operations: list[NewOperation] = []
    unkeyed: list[Snippet] = []
    for kind, group in groups:
        content = group[0].content
        if content is None:
            unkeyed += group
            continue
        ordered = tuple(sorted(group, key=lambda snippet: (snippet.start_ms, snippet.name)))
        operations.append(
            NewOperation(kind=kind, content=content, start_ms=ordered[0].start_ms, snippets=ordered)
        )
    operations.sort(key=lambda operation: (operation.start_ms, operation.kind))

    warnings: list[str] = []
    if orphans:
        warnings.append(
            f"not recorded, no build, test run or install holds them: {_count_roles(orphans)}"
        )
    if unkeyed:
        warnings.append(
            f"not recorded, they name no configure: {_count_roles(unkeyed)}; "
            "the tree was configured before recording started, configure it once more"
        )
    unknown = sorted(
        {snippet.role for op in operations if op.kind == "other" for snippet in op.snippets}
    )
    if unknown:
        warnings.append(
            f"stored under other/, roles this longpole does not know: {', '.join(unknown)}"
        )
    return tuple(operations), tuple(warnings)


def _holder(member: Snippet, heads: Sequence[Snippet]) -> int | None:
    """Position in ``heads`` of the head that holds ``member``, or ``None`` when none does."""
    holders: list[int] = []
    for position, head in enumerate(heads):
        can_hold = head.role in _MEMBER_HEADS[member.role]
        started_inside = head.start_ms <= member.start_ms <= head.start_ms + head.duration_ms
        if can_hold and started_inside:
            holders.append(position)
    # Nested heads were never observed; the one that started last is the innermost.
    return max(holders, key=lambda position: heads[position].start_ms, default=None)


def _count_roles(snippets: Sequence[Snippet]) -> str:
    """Count snippets by role for a warning, e.g. ``2 compile, 1 custom``."""
    counts = Counter(snippet.role for snippet in snippets)
    return ", ".join(f"{counts[role]} {role}" for role in sorted(counts))


def raw_dir(capture: Path) -> Path:
    """Where a capture directory keeps CMake's files."""
    return capture / "raw" / "core.cmake"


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


def store_files(
    index: Path,
    raw: Path,
    *,
    hook: str,
    build_dir: Path,
    source_data: Path,
    snippets: tuple[str, ...],
) -> tuple[str, ...]:
    """Copy an index and its files into ``raw``; at ``postGenerate`` the File API reply too.

    After a configure and after a build the tests are listed as well, into
    ``ctest.json``. Returns warnings: a referenced file that is missing or
    points outside the data directory, or a listing ``ctest`` could not
    give. The capture is usable without them.

    Raises:
        FileNotFoundError: The index or a snippet it lists is missing.
        FieldError: The index is not a JSON object or its ``trace`` is not a string.
        ValueError: A snippet name is absolute or climbs out with ``..``.
        OSError: A file cannot be copied.
    """
    # The reply is rewritten by every generate, so the copy taken right after
    # one describes the tree every build until the next configure runs on.
    reply = fileapi.reply_dir(build_dir)
    warnings = copy_index(index, source_data, raw, snippets=snippets)
    if hook == "postGenerate" and reply.is_dir():
        copy_reply(reply, raw)
    if hook in _LISTING_HOOKS:
        warnings += _list_tests(build_dir, raw)
    return warnings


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


def _list_tests(build_dir: Path, raw: Path) -> tuple[str, ...]:
    """Write ``ctest.json`` for the build tree; the warning says why it is missing.

    Before a build, a test whose executable does not exist yet has no
    command in the listing, so the listing is taken again after the build.
    """
    ctest = tooling.read_cache(build_dir).ctest_command
    if ctest is None:
        return ("tests not listed: the build cache names no ctest",)
    try:
        listing = tooling.ctest_show_only(ctest, build_dir)
    except CMakeToolError as exc:
        return (f"tests not listed: ctest --show-only failed: {exc}",)
    ctest_path(raw).write_text(listing, encoding="utf-8")
    return ()
