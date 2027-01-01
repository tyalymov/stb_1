from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Final

from longpole.cmake import fileapi, tooling
from longpole.errors import CMakeToolError, LongpoleError
from longpole.jsonfields import FieldError, Fields, Json, load_object
from longpole.model import Manifest, OperationKind, Tree
from longpole.paths import stays_inside
from longpole.store import (
    ALL_KINDS,
    CTEST,
    FILEAPI,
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
    """Group one index's snippets into operations, ordered by start, then kind.

    The warnings say what was left out (``docs/store-format.md``, "How an index is split").
    """
    heads = [snippet for snippet in snippets if snippet.role in _HEAD_KIND]
    held = [(_holder(s, heads), s) for s in snippets if s.role in _MEMBER_HEADS]
    orphans = [member for holder, member in held if holder is None]
    known = {*_HEAD_KIND, *_MEMBER_HEADS, "configure", "generate"}
    unknown = [snippet for snippet in snippets if snippet.role not in known]
    by_content: dict[str | None, list[Snippet]] = {}
    for snippet in snippets:
        if snippet.role in {"configure", "generate"}:
            by_content.setdefault(snippet.content, []).append(snippet)
    configures = [_by_start(group) for group in by_content.values()]
    generated = [(group, _failed_generate(group)) for group in configures]

    # Each head with the members it holds, the head first.
    with_members = [[head, *(m for holder, m in held if holder is head)] for head in heads]
    # Each group with the snippet that gives its content file and its start: the head, or the
    # first snippet of a configure, whose snippets share one content file. A failed configure
    # leaves before the content check: a failed first configure names no content file, and the
    # unkeyed warning would blame a tree configured before recording started.
    groups: list[tuple[OperationKind, Snippet, tuple[Snippet, ...]]] = [
        *((_HEAD_KIND[group[0].role], group[0], _by_start(group)) for group in with_members),
        *(("configure", group[0], group) for group, failed in generated if failed is None),
    ]
    unkeyed = list(chain.from_iterable(g for _, lead, g in groups if lead.content is None))
    operations = [
        NewOperation(kind=kind, content=lead.content, start_ms=lead.start_ms, snippets=group)
        for kind, lead, group in groups
        if lead.content is not None
    ]
    operations.sort(key=lambda operation: (operation.start_ms, ALL_KINDS.index(operation.kind)))

    warnings = [
        "a configure whose generate failed is not stored: it started at "
        f"{operation_name(group[0].start_ms)} UTC, its generate ended with {failed}"
        for group, failed in generated
        if failed is not None
    ]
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


def _holder(member: Snippet, heads: Sequence[Snippet]) -> Snippet | None:
    candidates = [
        head
        for head in heads
        if head.role in _MEMBER_HEADS[member.role]
        and (member.role == "test" or member.content == head.content)
    ]
    holders = [
        head
        for head in candidates
        if head.start_ms <= member.start_ms <= head.start_ms + head.duration_ms
    ]
    if holders:
        # The ``build`` snippet of a plain ninja or make run ends after the tool returned
        # (docs/cmake-behaviors.md, row 22), so two heads can hold one start; the head that
        # started last ran the step.
        return max(holders, key=lambda head: head.start_ms)
    # Ninja can record the start of a plain build a few ms after its first step started
    # (docs/cmake-behaviors.md, row 18).
    late = [
        head
        for head in candidates
        if head.role == "build" and 0 <= head.start_ms - member.start_ms <= member.duration_ms
    ]
    return late[0] if len(late) == 1 else None


def _by_start(snippets: Iterable[Snippet]) -> tuple[Snippet, ...]:
    return tuple(sorted(snippets, key=lambda snippet: (snippet.start_ms, snippet.name)))


def _failed_generate(configure: Sequence[Snippet]) -> int | None:
    """A failed generate fires no hook, so its whole group is not the configure it names.

    Its snippets name the content file of the configure before it, which left with its own
    ``postGenerate``, or none.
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
    counts = Counter(snippet.role for snippet in snippets)
    return ", ".join(f"{counts[role]} {role}" for role in sorted(counts))


@dataclass(frozen=True, kw_only=True)
class _Index:
    hook: str
    build_dir: Path
    data_dir: Path
    snippets: tuple[str, ...]
    host: Json | None


def record(index: Path, store: Store, *, labels: tuple[str, ...]) -> tuple[str, ...]:
    """Returns the warnings.

    All snippets are read before anything is written; each operation is then stored whole or not
    at all, so an error part way leaves the earlier ones.
    """
    source = _read_index(index)
    found, warnings = _read_snippets(source)
    operations, notes = split(found)
    warnings += notes

    cache = tooling.read_cache(source.build_dir)
    # The reply is rewritten by every generate, so the copy taken now belongs to the newest
    # configure: the one every build until the next configure runs on.
    newest_configure = _newest(operations, "configure")
    # The hooks after which the tests are listed, and the operation that gets the listing. A test
    # whose program does not exist yet has no command in the listing, so it is taken once
    # configured and again once built.
    listed = (
        newest_configure
        if source.hook == "postGenerate"
        else _newest(operations, "build")
        if source.hook == "postCMakeBuild"
        else None
    )
    for operation in operations:
        warnings += _store_operation(
            store, operation, source, cache, labels, listed, newest_configure
        )
    return tuple(warnings)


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
        if not stays_inside(name):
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


def _newest(operations: Sequence[NewOperation], kind: OperationKind) -> NewOperation | None:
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
    configure = store.configure_of(key)
    if configure is not None:
        # A delayed build can come with the callback of a later configure and its labels.
        labels = store.manifest(configure).labels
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
        listing_config: str | None = None
        if operation is listed:
            configs = {s.config for s in operation.snippets if s.config is not None}
            listing_config = configs.pop() if len(configs) == 1 else cache.build_type
            # Without ``-C`` a multi-config tree's listing lacks the programs and may be empty.
            if listing_config is not None or not cache.multi_config:
                notes.extend(
                    _list_tests(
                        cache.ctest_command,
                        index.build_dir,
                        staging,
                        store_dir=store.root,
                        config=listing_config,
                    )
                )
        return Manifest(
            hook=index.hook,
            labels=labels,
            host=index.host,
            warnings=tuple(notes),
            listing_config=listing_config,
        )

    name = None if operation.kind == "configure" else operation_name(operation.start_ms)
    if not store.write_operation(key, operation.kind, name, fill):
        # Every configure writes a content file of its own, and :func:`split` drops one whose
        # generate failed, so only the same index delivered twice gets here; the first stays.
        return [f"the configure of {key} is stored already; this one was not"]
    return notes


def _copy_referenced(source_data: Path, target: Path, path: str) -> str | None:
    if not stays_inside(path):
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
    if ctest is None:
        return ("tests not listed: the build cache names no ctest",)
    try:
        listing = tooling.ctest_show_only(ctest, build_dir, store_dir=store_dir, config=config)
    except CMakeToolError as exc:
        return (f"tests not listed: ctest --show-only failed: {exc}",)
    (target / CTEST).write_text(listing, encoding="utf-8")
    return ()
