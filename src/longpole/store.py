"""The store: what CMake recorded, organised by configure.

A store is a directory with one folder per configure key
(``docs/store-format.md``). A configure key names the configure that generated
the build system: the UTC time of its content file and a hash of the build
tree. Under it lie ``tree.json``, the configure's ``content/`` file, the one
``configure/`` operation, one folder per build, test run and install, named
by its UTC start. This module is the only one that knows the layout: the
callback writes through it and every reader finds operations through it.

Every command that reads or writes a store gets its path as the first argument;
nothing looks for it in the environment or the working directory.

Builds are addressed by references: ``latest``, ``latest~N``,
``label:<name>``, a build's id or a prefix of its name; keys by ``latest``,
``latest~N`` or a prefix. Names are compared by the times they hold, never
as strings (:func:`key_time`, :func:`operation_time`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, get_args

from longpole.cmake import snippets
from longpole.errors import StoreFormatError, UnknownReferenceError
from longpole.jsonfields import FieldError, load_dataclass, load_object
from longpole.model import STORE_FORMAT_VERSION, Manifest, Tree

MANIFEST: Final = "manifest.json"
"""An operation's manifest, written last: a folder that has one is complete."""

TREE: Final = "tree.json"
"""A key's build tree, CMake version and generator."""

CTEST: Final = "ctest.json"
"""The test listing ``ctest --show-only=json-v1`` gave, in a configure or a build."""

FILEAPI: Final = "fileapi"
"""The copy of the File API reply, in a configure."""

CONTENT: Final = "content"
"""A key's folder with its configure's content file; a snippet's ``cmakeContent`` starts with it."""

OperationKind = Literal["configure", "build", "test", "install", "other"]
"""What an operation under a configure key is; also the name of the folder it lies in."""

ALL_KINDS: Final[tuple[OperationKind, ...]] = get_args(OperationKind)

_LATEST_PATTERN = re.compile(r"^latest(?:~(\d+))?$")
_CONTENT_NAME = re.compile(r"^content/cmake-(\d{4}-\d{2}-\d{2})T(\d{2}-\d{2}-\d{2})-(\d{4})\.json$")
_KEY_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(\d{4})_[0-9a-f]{6}$")
_OPERATION_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(\d{3})(?:-\d+)?$")
_SECONDS = "%Y-%m-%d_%H-%M-%S"
_NOT_SNIPPETS = frozenset({MANIFEST, CTEST})


def configure_key(content: str, build_dir: Path) -> str:
    """Name the configure that wrote ``content``, e.g. ``2026-12-20_19-46-44.0911_3fa2c1``.

    ``content`` is a snippet's ``cmakeContent``, such as
    ``content/cmake-2026-12-20T19-46-44-0911.json``. Its UTC time is copied digit for digit.
    The suffix is the first six hex digits of the sha256 of ``build_dir``, so two trees that
    share a store never share a key. The caller resolves ``build_dir`` first: one tree reached
    through a symlink must get one key.

    Raises:
        ValueError: ``content`` is not the name of a CMake content file.
    """
    match = _CONTENT_NAME.match(content)
    if match is None:
        raise ValueError(f"{content!r} is not the name of a CMake content file")
    date, seconds, millis = match.groups()
    digest = hashlib.sha256(os.fsencode(build_dir)).hexdigest()[:6]
    return f"{date}_{seconds}.{millis}_{digest}"


def operation_name(start_ms: int) -> str:
    """Name an operation by its head's ``timeStart`` in UTC, e.g. ``2026-12-20_19-46-45.103``.

    The local time zone plays no part, so the name does not depend on where the build ran.
    """
    seconds, millis = divmod(start_ms, 1000)
    return f"{datetime.fromtimestamp(seconds, UTC):{_SECONDS}}.{millis:03d}"


def key_time(key: str) -> datetime:
    """When the configure of a key wrote its content file, in UTC.

    The four digits after the dot are milliseconds, not a fraction: ``.0911`` here and ``.911``
    in an operation name are the same moment. Order keys and operations by these times, never
    by their names.

    Raises:
        ValueError: ``key`` is not a configure key.
    """
    match = _KEY_NAME.match(key)
    if match is None:
        raise ValueError(f"{key!r} is not a configure key")
    return _utc(match[1], match[2])


def operation_time(name: str) -> datetime:
    """When an operation started, in UTC; the ``-2``, ``-3`` of a repeated name is ignored.

    Raises:
        ValueError: ``name`` is not an operation name.
    """
    match = _OPERATION_NAME.match(name)
    if match is None:
        raise ValueError(f"{name!r} is not an operation name")
    return _utc(match[1], match[2])


def _utc(seconds: str, millis: str) -> datetime:
    """The UTC moment of a name's seconds part and its millisecond digits."""
    moment = datetime.strptime(seconds, _SECONDS).replace(tzinfo=UTC)
    return moment + timedelta(milliseconds=int(millis))


@dataclass(frozen=True, kw_only=True)
class Operation:
    """One stored configure, build, test run, install or ``other``.

    Attributes:
        key: The configure key it lies under.
        kind: What it is; also the folder it lies in.
        name: Its folder name, the UTC start of its head; ``None`` for the configure,
            which is the one ``configure/`` of its key.
        path: Its folder: the snippets at the top, unchanged, and the files they name.
        key_dir: The folder of its key; a snippet's ``cmakeContent`` is relative to it.
    """

    key: str
    kind: OperationKind
    name: str | None
    path: Path
    key_dir: Path

    @property
    def id(self) -> str:
        """``<key>/<kind>/<name>``, or ``<key>/configure``: its path in the store."""
        if self.name is None:
            return f"{self.key}/{self.kind}"
        return f"{self.key}/{self.kind}/{self.name}"

    @property
    def started(self) -> datetime:
        """When it started; for the configure, when it wrote its content file."""
        return key_time(self.key) if self.name is None else operation_time(self.name)

    def snippet_paths(self) -> tuple[Path, ...]:
        """CMake's snippet files of the operation, by name."""
        return tuple(
            sorted(
                path
                for path in self.path.glob("*.json")
                if path.is_file() and path.name not in _NOT_SNIPPETS
            )
        )


@dataclass(frozen=True, kw_only=True)
class Pass:
    """A build and the operations of its key that belong with it.

    Attributes:
        build: The build.
        configure: The configure of its key, or ``None`` when it was not recorded.
        test: The newest test run of the key that started after the build started and
            before the next build of the key, or ``None``.
        install: The newest install in the same window, or ``None``.
    """

    build: Operation
    configure: Operation | None
    test: Operation | None
    install: Operation | None


@dataclass(frozen=True, kw_only=True)
class Pruned:
    """What a prune did.

    Attributes:
        deleted: The deleted keys and operations as store paths, by key, then by start.
        failed: One line for each key or operation that could not be deleted, and why.
    """

    deleted: tuple[str, ...]
    failed: tuple[str, ...]


def _pick(
    ref: str,
    names: Sequence[str],
    labels: Callable[[int], tuple[str, ...]],
    noun: str,
    shown: Sequence[str] | None = None,
) -> int:
    """The position in ``names`` (oldest first) a reference names.

    ``latest~N`` counts back from the newest, ``label:<x>`` takes the newest whose
    ``labels`` hold ``x``, and anything else is a unique name or a unique prefix of one.
    ``shown`` is what the ambiguity error lists for each name, where names can repeat;
    the names themselves when ``None``.

    Raises:
        UnknownReferenceError: Nothing matches, or the name or prefix matches more than one.
    """
    latest = _LATEST_PATTERN.match(ref)
    if latest:
        back = int(latest.group(1) or 0)
        if back >= len(names):
            raise UnknownReferenceError(f"{ref}: the store has only {len(names)} {noun}(s)")
        return len(names) - 1 - back
    if ref.startswith("label:"):
        wanted = ref[len("label:") :]
        for position in reversed(range(len(names))):
            if wanted in labels(position):
                return position
        raise UnknownReferenceError(f"no {noun} labelled {wanted!r}")
    # A whole name wins over the longer names it is a prefix of, as ``x`` over ``x-2``; two
    # trees that share a store can still have operations of one name.
    matches = [position for position, name in enumerate(names) if name == ref] or [
        position for position, name in enumerate(names) if name.startswith(ref)
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise UnknownReferenceError(f"no {noun} matches {ref!r}")
    listed = names if shown is None else shown
    raise UnknownReferenceError(f"{ref!r} is ambiguous: {', '.join(listed[i] for i in matches)}")


def _by_start(operation: Operation) -> tuple[datetime, str, str]:
    """Sort key of operations: start, then key and name for those that start together."""
    return (operation.started, operation.key, operation.name or "")


def _listed(operations: Sequence[Operation]) -> list[Operation]:
    """Order operations by start, except that a configure goes first in its key.

    A configure's time is the end of its generate, and a ``cmake --build`` that re-runs
    CMake starts before that, so by start alone the build would come before the configure
    it ran on. The configure takes the start of its key's first operation instead.
    """
    first: dict[str, datetime] = {}
    for op in operations:
        first[op.key] = min(first.get(op.key, op.started), op.started)

    def order(op: Operation) -> tuple[datetime, bool, str, str]:
        if op.kind == "configure":
            return (first[op.key], False, op.key, "")
        return (op.started, True, op.key, op.name or "")

    return sorted(operations, key=order)


def _window(build: Operation, operations: Sequence[Operation]) -> list[Operation]:
    """The test runs and installs of ``operations`` in a build's window (:meth:`Store.pass_for`).

    ``operations`` are those of the build's key; the result keeps their order.
    """
    later = [op.started for op in operations if op.kind == "build" and op.started > build.started]
    closes = min(later, default=None)
    return [
        op
        for op in operations
        if op.kind in ("test", "install")
        and build.started <= op.started
        and (closes is None or op.started < closes)
    ]


def _doomed_operations(
    operations: Sequence[Operation], keep_builds: int, named: Collection[str]
) -> list[Operation]:
    """The operations of one key, oldest first, that a prune deletes from a key it keeps.

    The builds beyond the ``keep_builds`` newest go, and the builds ``named`` by id, each with
    the test runs and installs of its window. Windows are taken from all of ``operations``,
    so one build's window does not depend on another build that goes with it.
    """
    builds = [op for op in operations if op.kind == "build"]
    beyond_count = {op.id for op in builds[: max(len(builds) - keep_builds, 0)]}
    doomed: set[str] = set()
    for build in builds:
        if build.id in beyond_count or build.id in named:
            doomed.update(op.id for op in (build, *_window(build, operations)))
    return [op for op in operations if op.id in doomed]


def _write_json(path: Path, document: object) -> None:
    """Write one JSON document with stable key order, atomically.

    Raises:
        OSError: The file cannot be written.
    """
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


class Store:
    """The store on disk: operations by configure key.

    Attributes:
        root: The store directory.
    """

    root: Path

    def __init__(self, root: Path) -> None:
        """Open a store; nothing is created until the first write."""
        self.root = root

    def write_operation(
        self, key: str, kind: OperationKind, name: str | None, fill: Callable[[Path], Manifest]
    ) -> Operation:
        """Store an operation under its key; ``fill`` writes its files and returns its manifest.

        ``fill`` gets an empty staging folder inside the key; the manifest is written last and
        the folder is renamed into place only then, so a crash never leaves half an operation.
        A build, test run, install or ``other`` whose name is taken gets ``-2``, ``-3``, ...;
        ``name`` is ``None`` for the configure, which goes to ``<key>/configure``. When ``fill``
        raises, the staging folder is removed and nothing is stored.

        Raises:
            FileExistsError: The key's configure is already stored; ``fill`` did not run.
            OSError: A file cannot be written.
        """
        key_dir = self.root / key
        folder = key_dir / kind
        if name is None and folder.exists():
            raise FileExistsError(f"the configure of {key} is already stored")
        key_dir.mkdir(parents=True, exist_ok=True)
        # Not mkdtemp: its folder is private (0700), and the rename would keep that mode.
        staging = key_dir / f".staging-{uuid.uuid4().hex}"
        staging.mkdir()
        try:
            manifest = fill(staging)
            _write_json(staging / MANIFEST, asdict(manifest))
            if name is None:
                final = folder
            else:
                folder.mkdir(exist_ok=True)
                final = folder / name
                repeat = 1
                while final.exists():
                    repeat += 1
                    final = folder / f"{name}-{repeat}"
            staging.rename(final)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        stored_name = None if name is None else final.name
        return Operation(key=key, kind=kind, name=stored_name, path=final, key_dir=key_dir)

    def keep_tree(self, key: str, tree: Tree) -> None:
        """Write ``<key>/tree.json`` unless the key has one: the first capture of a key wins.

        Raises:
            OSError: The file cannot be written.
        """
        path = self.root / key / TREE
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(path, asdict(tree))

    def keep_content(self, key: str, source: Path) -> bool:
        """Copy a configure's content file to ``<key>/content/`` unless it is there already.

        Returns whether the key has the file now; ``False`` means ``source`` is missing.

        Raises:
            OSError: The file cannot be copied.
        """
        target = self.root / key / CONTENT / source.name
        if target.is_file():
            return True
        if not source.is_file():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.tmp")
        shutil.copy2(source, temporary)
        temporary.replace(target)
        return True

    def keys(self) -> list[str]:
        """Every configure key in the store, oldest first."""
        if not self.root.is_dir():
            return []
        found = [
            path.name
            for path in self.root.iterdir()
            if path.is_dir() and _KEY_NAME.match(path.name)
        ]
        return sorted(found, key=key_time)

    def operations(self, kinds: Sequence[OperationKind] = ALL_KINDS) -> list[Operation]:
        """Every complete operation of the given kinds, oldest first, across all keys.

        A configure comes before every other operation of its key, also a build that
        started before the configure's time: that build re-ran CMake.
        """
        found = [op for key in self.keys() for op in self._operations_of(key, kinds)]
        return _listed(found)

    def _operations_of(self, key: str, kinds: Sequence[OperationKind]) -> list[Operation]:
        """The complete operations of one key, unordered; staging folders are not complete."""
        key_dir = self.root / key
        found: list[Operation] = []
        for kind in kinds:
            folder = key_dir / kind
            if kind == "configure":
                if (folder / MANIFEST).is_file():
                    found.append(
                        Operation(key=key, kind=kind, name=None, path=folder, key_dir=key_dir)
                    )
                continue
            if not folder.is_dir():
                continue
            found.extend(
                Operation(key=key, kind=kind, name=path.name, path=path, key_dir=key_dir)
                for path in folder.iterdir()
                if _OPERATION_NAME.match(path.name) and (path / MANIFEST).is_file()
            )
        return found

    def tree(self, key: str) -> Tree | None:
        """The build tree of a key, or ``None`` when its ``tree.json`` is missing.

        Raises:
            StoreFormatError: The file is not the JSON the format promises.
        """
        path = self.root / key / TREE
        if not path.is_file():
            return None
        try:
            return load_dataclass(Tree, load_object(path))
        except FieldError as exc:
            raise StoreFormatError(f"{path}: {exc}") from exc

    def manifest(self, operation: Operation) -> Manifest:
        """Read an operation's manifest.

        Raises:
            StoreFormatError: The file is not the JSON the format promises, or the
                operation was stored in another format.
        """
        path = operation.path / MANIFEST
        try:
            document = load_object(path)
            found = document.get("format_version")
            if found != STORE_FORMAT_VERSION:
                raise StoreFormatError(
                    f"{operation.id} is store format {found}; "
                    f"this longpole reads format {STORE_FORMAT_VERSION}"
                )
            return load_dataclass(Manifest, document)
        except (FieldError, FileNotFoundError) as exc:
            raise StoreFormatError(f"{path}: {exc}") from exc

    def resolve_build(self, ref: str) -> Operation:
        """Turn a reference into one build.

        A reference is ``latest``, ``latest~N``, ``label:<x>``, the build's id
        (:attr:`Operation.id`, as ``store`` and ``store prune`` print it), or its name or a
        unique prefix of it.

        Raises:
            UnknownReferenceError: Nothing matches, or a prefix matches more than one build.
            StoreFormatError: ``label:`` met a manifest it cannot read.
        """
        found = self.operations(("build",))
        by_id = next((op for op in found if op.id == ref), None)
        if by_id is not None:
            return by_id
        position = _pick(
            ref,
            [op.path.name for op in found],
            lambda i: self.manifest(found[i]).labels,
            "build",
            shown=[op.id for op in found],
        )
        return found[position]

    def resolve_key(self, ref: str) -> str:
        """Turn a reference into a configure key: ``latest``, ``latest~N`` or a key prefix.

        Raises:
            UnknownReferenceError: Nothing matches, or a prefix matches more than one key.
        """
        keys = self.keys()
        return keys[_pick(ref, keys, lambda _: (), "configure key")]

    def pass_for(self, build: Operation) -> Pass:
        """The configure, test run and install that belong with a build.

        They come from the build's key. The window for tests and installs opens when the
        build starts, not when it ends, because a plain ``ninja`` run's snippet ends after
        the next command has started; it closes when the next build of the key starts. A
        ``ctest -N`` listing ran no test and is passed over.

        Raises:
            FileNotFoundError: A snippet of a test run vanished while it was read.
            SnippetFormatError: A snippet of a test run is not a JSON object.
        """
        configure = next(iter(self._operations_of(build.key, ("configure",))), None)
        mine = sorted(self._operations_of(build.key, ("build", "test", "install")), key=_by_start)
        window = _window(build, mine)
        tests = [
            op
            for op in window
            if op.kind == "test"
            and not any(snippets.read_show_only(path) for path in op.snippet_paths())
        ]
        installs = [op for op in window if op.kind == "install"]
        return Pass(
            build=build,
            configure=configure,
            test=tests[-1] if tests else None,
            install=installs[-1] if installs else None,
        )

    def prune(
        self,
        *,
        keep_builds: int,
        older_than: timedelta,
        builds: Sequence[Operation] = (),
        keys: Sequence[str] = (),
    ) -> Pruned:
        """Delete everything any rule names, key by key, oldest key first.

        A key goes whole when its newest operation is older than ``older_than`` or when
        ``keys`` names it. In every other key, the builds beyond the ``keep_builds`` newest go,
        and so do the ``builds`` named. A build takes the test runs and installs of its window
        (:meth:`pass_for`): left alone, they would fall into the window of the build before it.
        Configures stay. ``keep_builds`` must not be negative; the ``store prune`` command
        refuses one.

        A key with a staging folder is left alone and reported: a capture is writing into it,
        or one was killed and left the folder behind. Only a person can tell which. A folder
        that cannot be deleted is reported, and the prune goes on with the next one.
        """
        by_key: dict[str, list[Operation]] = {key: [] for key in self.keys()}
        for op in self.operations():
            by_key[op.key].append(op)
        floor = datetime.now(UTC) - older_than
        named = {op.id for op in builds}
        deleted: list[str] = []
        failed: list[str] = []
        for key, operations in by_key.items():
            newest = max([key_time(key), *(op.started for op in operations)])
            if key in keys or newest < floor:
                doomed = {key: self.root / key}
            else:
                chosen = _doomed_operations(operations, keep_builds, named)
                doomed = {op.id: op.path for op in chosen}
            if not doomed:
                continue
            staging = sorted(path.name for path in (self.root / key).glob(".staging-*"))
            if staging:
                failed.append(
                    f"{key}: left alone, {staging[0]} is there; a capture is writing into it,"
                    " or one was killed: then remove that folder"
                )
                continue
            for name, path in doomed.items():
                try:
                    shutil.rmtree(path)
                except OSError as exc:
                    failed.append(f"{name}: {exc}")
                else:
                    deleted.append(name)
        return Pruned(deleted=tuple(deleted), failed=tuple(failed))

    def find_build(self, ref: str = "latest") -> Operation | None:
        """The build a reference names; ``None`` only for ``latest`` in a store with no build.

        Raises:
            UnknownReferenceError: Nothing matches, or a prefix matches more than one build.
            StoreFormatError: ``label:`` met a manifest it cannot read.
        """
        if ref == "latest" and not self.operations(("build",)):
            return None
        return self.resolve_build(ref)
