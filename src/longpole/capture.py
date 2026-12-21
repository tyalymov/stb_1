"""Storing what CMake delivers with one index, before CMake deletes it.

CMake calls the callback once per hook with an index of every snippet that
piled up in its data directory since the last hook. :func:`split` groups those
snippets into operations: a configure, a build, a test run, an install, or
``other`` for a role longpole does not know. :func:`record` stores each one
under its configure key (:mod:`longpole.store`): the snippets unchanged, the
compile traces they name, the configure's content file, the index's own trace,
the File API reply and the test listing. Nothing is parsed beyond what the
split needs, so data of a CMake newer than longpole is stored all the same.
"""

from __future__ import annotations

import logging
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from longpole import __version__
from longpole.cmake import fileapi, tooling
from longpole.errors import CMakeToolError, IndexFormatError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import Manifest, Tree
from longpole.store import (
    CTEST,
    FILEAPI,
    Operation,
    OperationKind,
    Store,
    configure_key,
    operation_name,
)

log = logging.getLogger(__name__)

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
    # `cmake --build --target install` and `ninja install` write `install` inside the build;
    # `cmake --install` writes a `cmakeInstall` alone (docs/cmake-behaviors.md, row 10).
    "install": _BUILD_HEADS | {"cmakeInstall"},
}
"""Roles that join a head's operation, and the head roles that can hold them."""

_CONFIGURE_ROLES: Final = frozenset({"configure", "generate"})

_BUILD_STEPS: Final = frozenset({"compile", "link", "custom"})
"""Roles of the steps a build runs; a plain run without them may have lost them."""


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
        result: ``result``, the exit code of the step, or ``None`` when the snippet has none.
    """

    name: str
    role: str
    start_ms: int
    duration_ms: int
    content: str | None
    trace_file: str | None
    result: int | None = None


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
    configures; each carries its own content file. A configure whose ``generate`` failed is
    dropped: it names the content file of the configure before it, or none when no configure
    generated yet. Returns the operations and one warning for each kind of loss: members no
    head holds, operations that name no content file, a failed configure.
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
    warnings: list[str] = []
    for kind, group in groups:
        ordered = tuple(sorted(group, key=lambda snippet: (snippet.start_ms, snippet.name)))
        # Before the content check: a failed first configure names no content file, and the
        # unkeyed warning would blame a tree configured before recording started.
        failed = _failed_generate(ordered) if kind == "configure" else None
        if failed is not None:
            warnings.append(
                "a configure whose generate failed is not stored: it started at "
                f"{operation_name(ordered[0].start_ms)} UTC, its generate ended with {failed}"
            )
            continue
        content = group[0].content
        if content is None:
            unkeyed += group
            continue
        operations.append(
            NewOperation(kind=kind, content=content, start_ms=ordered[0].start_ms, snippets=ordered)
        )
    operations.sort(key=lambda operation: (operation.start_ms, operation.kind))

    if orphans:
        warnings.append(
            f"not recorded, no build, test run or install holds them: {_count_roles(orphans)}"
        )
    if unkeyed:
        warnings.append(
            f"not recorded, they name no configure: {_count_roles(unkeyed)}; "
            "the tree was configured before recording started, configure it once more"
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


def _failed_generate(configure: Sequence[Snippet]) -> int | None:
    """The non-zero ``result`` of a configure's ``generate``, or ``None`` when none failed.

    A failed generate fires no hook, and its ``configure`` and ``generate`` snippets name the
    content file of the configure before it. That configure left with its own ``postGenerate``
    index, which longpole always registers, so the whole group is the failed one. When no
    configure generated yet, the two snippets name no content file instead.
    """
    return next(
        (
            snippet.result
            for snippet in configure
            if snippet.role == "generate" and snippet.result not in (None, 0)
        ),
        None,
    )


def _count_roles(snippets: Sequence[Snippet]) -> str:
    """Count snippets by role for a warning, e.g. ``2 compile, 1 custom``."""
    counts = Counter(snippet.role for snippet in snippets)
    return ", ".join(f"{counts[role]} {role}" for role in sorted(counts))


_HOOK_KIND: Final[Mapping[str, OperationKind]] = {
    "postGenerate": "configure",
    "postCMakeBuild": "build",
    "postCTest": "test",
    "postCMakeInstall": "install",
}
"""The operation each hook fires after; the newest of that kind keeps the index's own trace."""

_LISTING_HOOKS: Final = frozenset({"postGenerate", "postCMakeBuild"})
"""Hooks after which the tests are listed; the operation that keeps the trace keeps the listing.

A test whose program does not exist yet has no command in the listing, so it is
taken once configured and again once built.
"""


@dataclass(frozen=True, kw_only=True)
class Recording:
    """What :func:`record` did with one index.

    Attributes:
        hook: The hook that fired.
        listed: How many snippets the index listed.
        stored: The operations stored, by start.
        warnings: What was not stored, or stored incomplete; a warning about one
            operation is in its manifest too.
    """

    hook: str
    listed: int
    stored: tuple[Operation, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class _Index:
    """What :func:`record` reads from an index; the vendored schema is not consulted."""

    hook: str
    build_dir: Path
    data_dir: Path
    snippets: tuple[str, ...]
    trace: str | None
    host: Json | None


def record(index: Path, store: Store, *, labels: tuple[str, ...]) -> Recording:
    """Store the operations an index delivers, each under its configure key.

    The snippets are read before anything is written, so a bad index or a missing
    snippet stores nothing. Each operation is then written whole or not at all, one
    after another; an error part way leaves the earlier ones stored. A snippet that
    cannot be read, an operation without a configure key, a configure whose generate
    failed and a configure stored before are left out with a warning.

    Raises:
        IndexFormatError: The index lacks a field the copy needs.
        FileNotFoundError: The index or a snippet it lists is already gone.
        ValueError: A snippet name is absolute or climbs out with ``..``.
        OSError: The store cannot be written.
    """
    source = _read_index(index)
    found, warnings = _read_snippets(source)
    operations, notes = split(found)
    warnings += notes
    if not operations:
        return Recording(
            hook=source.hook, listed=len(source.snippets), stored=(), warnings=tuple(warnings)
        )

    cache = tooling.read_cache(source.build_dir)
    of_hook = _newest(operations, _HOOK_KIND.get(source.hook))
    # The reply is rewritten by every generate, so the copy taken now belongs to the newest
    # configure: the one every build until the next configure runs on.
    newest_configure = _newest(operations, "configure")
    if source.trace is not None and of_hook is None:
        log.debug("%s: the index's trace is not stored, no operation of the hook", source.hook)
    stored: list[Operation] = []
    for operation in operations:
        written, notes = _store_operation(
            store, operation, source, cache, labels, of_hook, newest_configure
        )
        warnings += notes
        if written is not None:
            stored.append(written)
    return Recording(
        hook=source.hook,
        listed=len(source.snippets),
        stored=tuple(stored),
        warnings=tuple(warnings),
    )


def _read_index(index: Path) -> _Index:
    """Read the fields of an index that storing needs.

    Raises:
        FileNotFoundError: The index is gone.
        IndexFormatError: A field is missing or has the wrong type.
    """
    try:
        fields = Fields(load_object(index))
        return _Index(
            hook=fields.string("hook"),
            build_dir=Path(fields.string("buildDir")).resolve(),
            data_dir=Path(fields.string("dataDir")),
            snippets=fields.strings("snippets"),
            trace=fields.optional_string("trace"),
            host=fields.optional_object("staticSystemInformation"),
        )
    except FieldError as exc:
        raise IndexFormatError(f"index file {index}: {exc}; nothing recorded") from exc


def _read_snippets(index: _Index) -> tuple[list[Snippet], list[str]]:
    """Read what splitting needs from each snippet; one that cannot be read is a warning.

    Raises:
        ValueError: A name is absolute or climbs out with ``..``.
        FileNotFoundError: A snippet is gone.
    """
    found: list[Snippet] = []
    warnings: list[str] = []
    for name in index.snippets:
        if not _inside_data_dir(name):
            raise ValueError(f"snippet {name!r} is not inside the data directory")
        try:
            fields = Fields(load_object(index.data_dir / name))
            found.append(
                Snippet(
                    name=name,
                    role=fields.string("role"),
                    start_ms=fields.integer("timeStart"),
                    duration_ms=fields.integer("duration"),
                    content=fields.optional_string("cmakeContent"),
                    trace_file=fields.optional_string("traceFile"),
                    result=fields.optional_int("result"),
                )
            )
        except FieldError as exc:
            warnings.append(f"{name}: not recorded, it cannot be read: {exc}")
    return found, warnings


def _newest(operations: Sequence[NewOperation], kind: OperationKind | None) -> NewOperation | None:
    """The operation of a kind that started last, or ``None``."""
    return max(
        (operation for operation in operations if operation.kind == kind),
        key=lambda operation: operation.start_ms,
        default=None,
    )


def _store_operation(
    store: Store,
    operation: NewOperation,
    index: _Index,
    cache: tooling.CacheInfo,
    labels: tuple[str, ...],
    of_hook: NewOperation | None,
    newest_configure: NewOperation | None,
) -> tuple[Operation | None, list[str]]:
    """Store one operation with its key's tree and content file; returns it and its warnings.

    ``of_hook`` keeps the index's trace and, after a configure or a build, the test listing;
    ``newest_configure`` keeps the File API reply.

    Raises:
        FileNotFoundError: A snippet vanished since it was read.
        OSError: The store cannot be written.
    """
    try:
        key = configure_key(operation.content, index.build_dir)
    except ValueError as exc:
        return None, [f"{operation.kind} not recorded: {exc}"]
    tree = Tree(
        build_dir=str(index.build_dir), cmake_version=cache.cmake_version, generator=cache.generator
    )
    store.keep_tree(key, tree)
    notes: list[str] = []
    if not store.keep_content(key, index.data_dir / operation.content):
        notes.append(f"{operation.content}: referenced but missing, not stored")
    roles = {snippet.role for snippet in operation.snippets}
    if operation.kind == "other":
        notes.append(f"roles this longpole does not know: {', '.join(sorted(roles))}")
    if "build" in roles and not roles & _BUILD_STEPS:
        notes.append(
            "no compile, link or custom step came with this ninja or make run: either "
            "nothing was out of date, or a hook fired before the run wrote its build snippet "
            "and its steps were dropped then with a warning (docs/cmake-behaviors.md, row 22)"
        )

    def fill(staging: Path) -> Manifest:
        for snippet in operation.snippets:
            shutil.copy2(index.data_dir / snippet.name, staging / snippet.name)
        referenced = [s.trace_file for s in operation.snippets if s.trace_file is not None]
        if operation is of_hook and index.trace is not None:
            referenced.append(index.trace)
        for path in referenced:
            warning = _copy_referenced(index.data_dir, staging, path)
            if warning is not None:
                notes.append(warning)
        reply = fileapi.reply_dir(index.build_dir)
        if operation is newest_configure and reply.is_dir():
            shutil.copytree(reply, staging / FILEAPI)
        if operation is of_hook and index.hook in _LISTING_HOOKS:
            notes.extend(_list_tests(cache.ctest_command, index.build_dir, staging))
        return Manifest(
            tool_version=__version__,
            hook=index.hook,
            labels=labels,
            host=index.host,
            warnings=tuple(notes),
        )

    name = None if operation.kind == "configure" else operation_name(operation.start_ms)
    try:
        written = store.write_operation(key, operation.kind, name, fill)
    except FileExistsError:
        # Every configure writes a content file of its own, and :func:`split` drops one whose
        # generate failed, so only the same index delivered twice gets here; the first stays.
        return None, [f"the configure of {key} is stored already; this one was not"]
    return written, notes


def _inside_data_dir(path: str) -> bool:
    """Whether a path from CMake's data stays under the data directory: relative, no ``..``."""
    parts = PurePosixPath(path)
    return not parts.is_absolute() and ".." not in parts.parts


def _copy_referenced(source_data: Path, target: Path, path: str) -> str | None:
    """Copy one file a snippet or the index points at; the warning says why not.

    Paths in CMake's data are relative to its data directory. An absolute
    path or one climbing out of it is not copied: the callback must not read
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


def _list_tests(ctest: Path | None, build_dir: Path, target: Path) -> tuple[str, ...]:
    """Write ``ctest.json`` for the build tree into ``target``; the warning says why not."""
    if ctest is None:
        return ("tests not listed: the build cache names no ctest",)
    try:
        listing = tooling.ctest_show_only(ctest, build_dir)
    except CMakeToolError as exc:
        return (f"tests not listed: ctest --show-only failed: {exc}",)
    (target / CTEST).write_text(listing, encoding="utf-8")
    return ()
