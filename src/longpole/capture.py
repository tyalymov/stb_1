"""Storing what CMake delivers with one index, before CMake deletes it.

CMake calls the callback once per hook with an index of every snippet that
piled up in its data directory since the last hook. :func:`split` groups those
snippets into operations: a configure, a build, a test run or an install.
:func:`record` stores each one under its configure key (:mod:`longpole.store`):
the snippets unchanged, the compile traces they name, the configure's content
file, the File API reply and the test listing. Nothing is parsed beyond what
the split needs, so fields a newer CMake adds are stored all the same.
"""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from longpole.cmake import fileapi, tooling
from longpole.cmake.snippets import inside_data_dir
from longpole.errors import CMakeToolError, LongpoleError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import Manifest, Tree
from longpole.store import (
    ALL_KINDS,
    CTEST,
    FILEAPI,
    OperationKind,
    Store,
    configure_key,
    operation_name,
)

_HEAD_KIND: Final[Mapping[str, OperationKind]] = {
    "cmakeBuild": "build",
    "build": "build",
    "ctest": "test",
    "cmakeInstall": "install",
}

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


@dataclass(frozen=True, kw_only=True)
class Snippet:
    # Relative to CMake's data directory, as the index lists it.
    name: str
    role: str
    start_ms: int
    duration_ms: int
    # ``cmakeContent``, the content file of the configure that generated the build
    # system. No ``test`` snippet has it, nor any snippet of a tree configured before
    # recording started.
    content: str | None
    # Relative to the data directory.
    trace_file: str | None
    result: int | None = None
    config: str | None = None


@dataclass(frozen=True, kw_only=True)
class NewOperation:
    kind: OperationKind
    content: str
    # The head's ``timeStart``, or for a configure the earliest of its snippets.
    start_ms: int
    # By start, then name.
    snippets: tuple[Snippet, ...]


def split(snippets: Sequence[Snippet]) -> tuple[tuple[NewOperation, ...], tuple[str, ...]]:
    """Group the snippets of one index into operations, ordered by start, then kind.

    A configure is all ``configure`` and ``generate`` snippets that name one content file. A
    build, test run or install is a head snippet plus each member of its content file, or of
    none, whose start lies in the head's ``[timeStart, timeStart + duration]``. A member no
    head holds so joins the one ``build`` head that started while it ran. An index may hold
    operations of several configures. A configure whose ``generate`` failed is
    dropped: it names the content file of the configure before it, or none when no configure
    generated yet. Returns the operations and one warning for each kind of loss: members no
    head holds, operations that name no content file, a failed configure, roles this module
    does not know.
    """
    heads = [snippet for snippet in snippets if snippet.role in _HEAD_KIND]
    by_head: list[list[Snippet]] = [[head] for head in heads]
    by_content: dict[str | None, list[Snippet]] = {}
    orphans: list[Snippet] = []
    unknown: list[Snippet] = []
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
        if snippet.role in {"configure", "generate"}:
            by_content.setdefault(snippet.content, []).append(snippet)
        else:
            unknown.append(snippet)

    # A head comes first in its group, and a group by content shares one content file.
    groups: list[tuple[OperationKind, list[Snippet]]] = [
        (_HEAD_KIND[group[0].role], group) for group in by_head
    ]
    groups.extend(("configure", group) for group in by_content.values())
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
        start_ms = ordered[0].start_ms if kind == "configure" else group[0].start_ms
        operations.append(
            NewOperation(kind=kind, content=content, start_ms=start_ms, snippets=ordered)
        )
    operations.sort(key=lambda operation: (operation.start_ms, ALL_KINDS.index(operation.kind)))

    if orphans:
        warnings.append(
            f"not recorded, no build, test run or install holds them: {_count_roles(orphans)}"
        )
    if unkeyed:
        warnings.append(
            f"not recorded, they name no configure: {_count_roles(unkeyed)}; "
            "the tree was configured before recording started, configure it once more"
        )
    if unknown:
        warnings.append(f"not recorded, roles this longpole does not know: {_count_roles(unknown)}")
    return tuple(operations), tuple(warnings)


def _holder(member: Snippet, heads: Sequence[Snippet]) -> int | None:
    """Position in ``heads`` of the head that holds ``member``, or ``None`` when none does."""
    holders: list[int] = []
    late: list[int] = []
    for position, head in enumerate(heads):
        same_configure = member.content in (None, head.content)
        if head.role not in _MEMBER_HEADS[member.role] or not same_configure:
            continue
        if head.start_ms <= member.start_ms <= head.start_ms + head.duration_ms:
            holders.append(position)
        # Ninja can record the start of a plain build a few ms after its first step started
        # (docs/cmake-behaviors.md, row 18).
        elif head.role == "build" and 0 <= head.start_ms - member.start_ms <= member.duration_ms:
            late.append(position)
    if holders:
        # The ``build`` snippet of a plain ninja or make run ends after the tool returned
        # (docs/cmake-behaviors.md, row 22), so two heads can hold one start; the head that
        # started last ran the step.
        return max(holders, key=lambda position: heads[position].start_ms)
    return late[0] if len(late) == 1 else None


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


_LISTING_KIND: Final[Mapping[str, OperationKind]] = {
    "postGenerate": "configure",
    "postCMakeBuild": "build",
}
"""The hooks after which the tests are listed, and the operation that gets the listing.

A test whose program does not exist yet has no command in the listing, so it is
taken once configured and again once built.
"""


@dataclass(frozen=True, kw_only=True)
class Recording:
    hook: str
    # What was not stored, or stored incomplete; a warning about one operation is in
    # its manifest too.
    warnings: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class _Index:
    hook: str
    build_dir: Path
    data_dir: Path
    snippets: tuple[str, ...]
    host: Json | None


def record(index: Path, store: Store, *, labels: tuple[str, ...]) -> Recording:
    """Store the operations an index delivers, each under its configure key.

    The snippets are read before anything is written, so a bad index or a missing
    snippet stores nothing. Each operation is then written whole or not at all, one
    after another; an error part way leaves the earlier ones stored. A snippet that
    cannot be read, an operation without a configure key, a configure whose generate
    failed and a configure stored before are left out with a warning.
    """
    source = _read_index(index)
    found, warnings = _read_snippets(source)
    operations, notes = split(found)
    warnings += notes
    if not operations:
        return Recording(hook=source.hook, warnings=tuple(warnings))

    cache = tooling.read_cache(source.build_dir)
    listed = _newest(operations, _LISTING_KIND.get(source.hook))
    # The reply is rewritten by every generate, so the copy taken now belongs to the newest
    # configure: the one every build until the next configure runs on.
    newest_configure = _newest(operations, "configure")
    for operation in operations:
        warnings += _store_operation(
            store, operation, source, cache, labels, listed, newest_configure
        )
    return Recording(hook=source.hook, warnings=tuple(warnings))


def _read_index(index: Path) -> _Index:
    try:
        fields = Fields(load_object(index))
        return _Index(
            hook=fields.string("hook"),
            build_dir=Path(fields.string("buildDir")).resolve(),
            data_dir=Path(fields.string("dataDir")),
            snippets=fields.strings("snippets"),
            host=fields.optional_object("staticSystemInformation"),
        )
    except (FieldError, OSError) as exc:
        raise LongpoleError(f"index file {index}: {exc}; nothing recorded") from exc


def _read_snippets(index: _Index) -> tuple[list[Snippet], list[str]]:
    found: list[Snippet] = []
    warnings: list[str] = []
    for name in index.snippets:
        if not inside_data_dir(name):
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
                    config=fields.optional_string("config") or None,
                )
            )
        except FieldError as exc:
            warnings.append(f"{name}: not recorded, it cannot be read: {exc}")
    return found, warnings


def _newest(operations: Sequence[NewOperation], kind: OperationKind | None) -> NewOperation | None:
    """The last in :func:`split`'s order: of equal starts, the one the store lists as newer."""
    return next((operation for operation in reversed(operations) if operation.kind == kind), None)


def _store_operation(
    store: Store,
    operation: NewOperation,
    index: _Index,
    cache: tooling.CacheInfo,
    labels: tuple[str, ...],
    listed: NewOperation | None,
    newest_configure: NewOperation | None,
) -> list[str]:
    """Store one operation with its key's tree and content file; returns its warnings.

    ``listed`` gets the test listing; ``newest_configure`` keeps the File API reply.
    """
    try:
        key = configure_key(operation.content, index.build_dir)
    except ValueError as exc:
        return [f"{operation.kind} not recorded: {exc}"]
    tree = Tree(
        build_dir=str(index.build_dir),
        source_dir=cache.source_dir,
        cmake_version=cache.cmake_version,
        generator=cache.generator,
    )
    store.keep_tree(key, tree)
    notes: list[str] = []
    if not store.keep_content(key, index.data_dir / operation.content):
        notes.append(f"{operation.content}: referenced but missing, not stored")
    roles = {snippet.role for snippet in operation.snippets}
    if "build" in roles and not roles & {"compile", "link", "custom"}:
        notes.append(
            "no compile, link or custom step came with this ninja or make run: either "
            "nothing was out of date, or a hook fired before the run wrote its build snippet "
            "and its steps were dropped then with a warning (docs/cmake-behaviors.md, row 22)"
        )

    def fill(staging: Path) -> Manifest:
        for snippet in operation.snippets:
            shutil.copy2(index.data_dir / snippet.name, staging / snippet.name)
            if snippet.trace_file is not None:
                warning = _copy_referenced(index.data_dir, staging, snippet.trace_file)
                if warning is not None:
                    notes.append(warning)
        reply = fileapi.reply_dir(index.build_dir)
        if operation is newest_configure and reply.is_dir():
            shutil.copytree(reply, staging / FILEAPI)
        if operation is listed:
            configs = {s.config for s in operation.snippets if s.config is not None}
            notes.extend(
                _list_tests(
                    cache.ctest_command,
                    index.build_dir,
                    staging,
                    store_dir=store.root,
                    config=configs.pop() if len(configs) == 1 else None,
                )
            )
        return Manifest(
            hook=index.hook,
            labels=labels,
            host=index.host,
            warnings=tuple(notes),
        )

    name = None if operation.kind == "configure" else operation_name(operation.start_ms)
    if not store.write_operation(key, operation.kind, name, fill):
        # Every configure writes a content file of its own, and :func:`split` drops one whose
        # generate failed, so only the same index delivered twice gets here; the first stays.
        return [f"the configure of {key} is stored already; this one was not"]
    return notes


def _copy_referenced(source_data: Path, target: Path, path: str) -> str | None:
    """Copy one file a snippet points at; the warning says why not.

    Paths in CMake's data are relative to its data directory. An absolute
    path or one climbing out of it is not copied: the callback must not read
    from or write to places the data directory does not own.
    """
    if not inside_data_dir(path):
        return f"{path}: not inside the data directory, not copied"
    source = source_data / path
    if not source.is_file():
        return f"{path}: referenced but missing, not copied"
    (target / path).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target / path)
    return None


def _list_tests(
    ctest: Path | None, build_dir: Path, target: Path, *, store_dir: Path, config: str | None
) -> tuple[str, ...]:
    """Write ``ctest.json`` for the build tree into ``target``; the warning says why not."""
    if ctest is None:
        return ("tests not listed: the build cache names no ctest",)
    try:
        listing = tooling.ctest_show_only(ctest, build_dir, store_dir=store_dir, config=config)
    except CMakeToolError as exc:
        return (f"tests not listed: ctest --show-only failed: {exc}",)
    (target / CTEST).write_text(listing, encoding="utf-8")
    return ()
