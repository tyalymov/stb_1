"""One folder per configure key (``docs/store-format.md``).

It holds a configure, and the builds, test runs and installs that ran on what it generated.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, get_args

from longpole.cmake import snippets
from longpole.errors import LongpoleError, StoreFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import STORE_FORMAT_VERSION, Manifest, OperationKind, Tree

MANIFEST: Final = "manifest.json"
TREE: Final = "tree.json"
CTEST: Final = "ctest.json"
FILEAPI: Final = "fileapi"
ALL_KINDS: Final[tuple[OperationKind, ...]] = get_args(OperationKind)

_LATEST_PATTERN = re.compile(r"^latest(?:~(\d+))?$")
_CONTENT_NAME = re.compile(r"^content/cmake-(\d{4}-\d{2}-\d{2})T(\d{2}-\d{2}-\d{2})-(\d{4})\.json$")
_KEY_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(\d{4})_[0-9a-f]{6}$")
_OPERATION_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(\d{3})(?:-\d+)?$")
_SECONDS = "%Y-%m-%d_%H-%M-%S"


def configure_key(content: str, build_dir: Path) -> str:
    """``build_dir`` must be resolved: one tree reached through a symlink must get one key."""
    match = _CONTENT_NAME.match(content)
    if match is None:
        raise ValueError(f"{content!r} is not the name of a CMake content file")
    date, seconds, millis = match.groups()
    digest = hashlib.sha256(os.fsencode(build_dir)).hexdigest()[:6]
    return f"{date}_{seconds}.{millis}_{digest}"


def operation_name(start_ms: int) -> str:
    seconds, millis = divmod(start_ms, 1000)
    return f"{datetime.fromtimestamp(seconds, UTC):{_SECONDS}}.{millis:03d}"


def key_time(key: str) -> datetime:
    """The four digits after the dot are milliseconds, not a fraction.

    So order keys and operations by their times, never by their names.
    """
    match = _KEY_NAME.match(key)
    if match is None:
        raise ValueError(f"{key!r} is not a configure key")
    return _utc(match[1], match[2])


def operation_time(name: str) -> datetime:
    match = _OPERATION_NAME.match(name)
    if match is None:
        raise ValueError(f"{name!r} is not an operation name")
    return _utc(match[1], match[2])


def _utc(seconds: str, millis: str) -> datetime:
    moment = datetime.strptime(seconds, _SECONDS).replace(tzinfo=UTC)
    return moment + timedelta(milliseconds=int(millis))


@dataclass(frozen=True, kw_only=True)
class Operation:
    key: str
    kind: OperationKind
    # The UTC start of its head, None for the configure.
    name: str | None
    path: Path
    # A snippet's ``cmakeContent`` is relative to it.
    key_dir: Path

    @property
    def id(self) -> str:
        if self.name is None:
            return f"{self.key}/{self.kind}"
        return f"{self.key}/{self.kind}/{self.name}"

    @property
    def started(self) -> datetime:
        return key_time(self.key) if self.name is None else operation_time(self.name)

    def snippet_paths(self) -> tuple[Path, ...]:
        return tuple(
            sorted(
                path
                for path in self.path.glob("*.json")
                if path.is_file() and path.name not in {MANIFEST, CTEST}
            )
        )


@dataclass(frozen=True, kw_only=True)
class Pass:
    build: Operation
    configure: Operation | None
    # The newest test run and install in the build's window, see :meth:`Store.pass_for`.
    test: Operation | None
    install: Operation | None
    # Those with a test listing, the preferred one first: the build, the earlier builds of the
    # key from the newest, then the configure (docs/cmake-behaviors.md, row 16).
    listings: tuple[Operation, ...]


@dataclass(frozen=True, kw_only=True)
class Pruned:
    # Keys and operations as store paths, by key, then by start.
    deleted: tuple[str, ...]
    # One line each: what could not be deleted, and why.
    failed: tuple[str, ...]


def _by_start(operation: Operation) -> tuple[datetime, str, int, int, str]:
    name = operation.name or ""
    # Names of one start, key and kind differ only in that number: the longer one has the larger.
    return (operation.started, operation.key, ALL_KINDS.index(operation.kind), len(name), name)


def _listed(operations: Sequence[Operation]) -> list[Operation]:
    """By start, but a configure goes first in its key.

    Its time is the end of its generate, and a ``cmake --build`` that re-runs CMake starts
    before that.
    """
    first: dict[str, datetime] = {}
    for op in operations:
        first[op.key] = min(first.get(op.key, op.started), op.started)

    def order(op: Operation) -> tuple[datetime, bool, tuple[datetime, str, int, int, str]]:
        configure = op.kind == "configure"
        return (first[op.key] if configure else op.started, not configure, _by_start(op))

    return sorted(operations, key=order)


def _window(build: Operation, operations: Sequence[Operation]) -> list[Operation]:
    """``operations`` must be those of the build's key."""
    later = [
        op.started for op in operations if op.kind == "build" and _by_start(op) > _by_start(build)
    ]
    closes = min(later, default=None)
    return [
        op
        for op in operations
        if op.kind in ("test", "install")
        and build.started <= op.started
        and (closes is None or op.started < closes)
    ]


def _write_json(path: Path, document: object) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


class Store:
    root: Path

    def __init__(self, root: Path) -> None:
        self.root = root

    def write_operation(
        self, key: str, kind: OperationKind, name: str | None, fill: Callable[[Path], Manifest]
    ) -> bool:
        """Stored whole or not at all: ``fill`` writes into a staging folder.

        Returns ``False``, without running ``fill``, when the key's configure is stored already.
        """
        key_dir = self.root / key
        folder = key_dir / kind
        if name is None and (folder / MANIFEST).is_file():
            return False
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
        return True

    def keep_tree(self, key: str, tree: Tree) -> None:
        path = self.root / key / TREE
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(path, asdict(tree))

    def keep_content(self, key: str, source: Path) -> bool:
        target = self.root / key / "content" / source.name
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
        try:
            found = [
                path.name
                for path in self.root.iterdir()
                if path.is_dir() and _KEY_NAME.match(path.name)
            ]
        except FileNotFoundError:
            return []
        except NotADirectoryError as exc:
            raise StoreFormatError(f"{self.root} is not a store directory") from exc
        except OSError as exc:
            raise StoreFormatError(f"{self.root}: {exc}") from exc
        return sorted(found, key=key_time)

    def operations(self, kinds: Sequence[OperationKind] = ALL_KINDS) -> list[Operation]:
        """Every complete operation of the given kinds, oldest first, across all keys."""
        found = [op for key in self.keys() for op in self._operations_of(key, kinds)]
        return _listed(found)

    def configure_of(self, key: str) -> Operation | None:
        return next(iter(self._operations_of(key, ("configure",))), None)

    def _operations_of(self, key: str, kinds: Sequence[OperationKind]) -> list[Operation]:
        key_dir = self.root / key
        found: list[Operation] = []
        try:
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
        except OSError as exc:
            raise StoreFormatError(f"{key_dir}: {exc}") from exc
        return found

    def tree(self, key: str) -> Tree | None:
        path = self.root / key / TREE
        try:
            document = load_object(path)
            wrong = document.keys() ^ {field.name for field in fields(Tree)}
            if wrong:
                raise FieldError(f"missing or unknown field {min(wrong)!r}")
            values = Fields(document)
            return Tree(
                build_dir=values.absolute_path("build_dir"),
                source_dir=(
                    None if document["source_dir"] is None else values.absolute_path("source_dir")
                ),
                cmake_version=values.optional_string("cmake_version"),
                generator=values.optional_string("generator"),
            )
        except FileNotFoundError:
            return None
        except (FieldError, OSError) as exc:
            raise StoreFormatError(f"{path}: {exc}") from exc

    def manifest(self, operation: Operation) -> Manifest:
        path = operation.path / MANIFEST
        try:
            document = load_object(path)
            values = Fields(document)
            found = values.integer("format_version")
            if found != STORE_FORMAT_VERSION:
                raise StoreFormatError(
                    f"{operation.id} is store format {found}; "
                    f"this longpole reads format {STORE_FORMAT_VERSION}"
                )
            unknown = document.keys() - {field.name for field in fields(Manifest)}
            if unknown:
                raise FieldError(f"unknown field {min(unknown)!r}")
            return Manifest(
                hook=values.string("hook"),
                labels=values.strings("labels"),
                host=values.optional_object("host"),
                warnings=values.strings("warnings"),
                listing_config=values.optional_string("listing_config"),
            )
        except (FieldError, OSError) as exc:
            raise StoreFormatError(f"{path}: {exc}") from exc

    def find_build(self, ref: str) -> Operation:
        """``ref`` is ``latest``, ``latest~N``, ``label:<x>``, a build's id or its name.

        A unique prefix of the name will do, and ``label:`` takes the newest build with it.
        """
        found = self.operations(("build",))
        if not found:
            message = f"no build recorded in {self.root}"
            if self.operations():
                # The callback works, so the build never ran, or it was a plain ninja or
                # make run that no hook has delivered yet.
                message += "; it holds other operations, such as a configure or a test run"
            raise LongpoleError(message)
        latest = _LATEST_PATTERN.match(ref)
        if latest:
            back = int(latest.group(1) or 0)
            if back >= len(found):
                raise LongpoleError(f"{ref}: the store has only {len(found)} build(s)")
            return found[-1 - back]
        if ref.startswith("label:"):
            wanted = ref[len("label:") :]
            for op in reversed(found):
                if wanted in self.manifest(op).labels:
                    return op
            raise LongpoleError(f"no build labelled {wanted!r}")
        # A whole name wins over the longer names it is a prefix of, as ``x`` over ``x-2``; two
        # trees that share a store can still have builds of one name.
        matches = [op for op in found if ref in (op.id, op.path.name)] or [
            op for op in found if op.path.name.startswith(ref)
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise LongpoleError(f"no build matches {ref!r}")
        raise LongpoleError(f"{ref!r} is ambiguous: {', '.join(op.id for op in matches)}")

    def pass_for(self, build: Operation) -> Pass:
        """The window for tests and installs opens at the build's start, not its end.

        A plain ``ninja`` run's snippet ends after the next command has started. The next build of
        the key closes the window. A ``ctest -N`` listing ran no test and is passed over.
        """
        configure = self.configure_of(build.key)
        mine = sorted(self._operations_of(build.key, ("build", "test", "install")), key=_by_start)
        newest_first = _window(build, mine)[::-1]
        test = next(
            (
                op
                for op in newest_first
                if op.kind == "test"
                and not any(snippets.read_show_only(path) for path in op.snippet_paths())
            ),
            None,
        )
        install = next((op for op in newest_first if op.kind == "install"), None)
        builds = [
            op for op in reversed(mine) if op.kind == "build" and _by_start(op) <= _by_start(build)
        ]
        listings = tuple(
            op for op in (*builds, configure) if op is not None and (op.path / CTEST).is_file()
        )
        return Pass(build=build, configure=configure, test=test, install=install, listings=listings)

    def prune(self, older_than: timedelta) -> Pruned:
        """A configure stays while its key holds something newer, which ran on it.

        A key with a staging folder is left alone and reported: a capture is writing it, or one
        was killed.
        """
        by_key: dict[str, list[Operation]] = {key: [] for key in self.keys()}
        for op in self.operations():
            by_key[op.key].append(op)
        floor = datetime.now(UTC) - older_than
        deleted: list[str] = []
        failed: list[str] = []
        for key, operations in by_key.items():
            newest = max([key_time(key), *(op.started for op in operations)])
            if newest < floor:
                doomed = {key: self.root / key}
            else:
                doomed = {
                    op.id: op.path
                    for op in operations
                    if op.kind != "configure" and op.started < floor
                }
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
