"""The store: what CMake recorded, organised by configure, and the reports made from it.

A store is a directory with one folder per configure key
(``docs/store-format.md``). A configure key names the configure that generated
the build system: the UTC time of its content file and a hash of the build
tree. Under it lie ``tree.json``, the configure's ``content/`` file, the one
``configure/`` operation, one folder per build, test run and install, named
by its UTC start, and ``reports/`` with one report per analyzed build. This
module is the only one that knows the layout: the callback writes through it
and every reader finds operations and reports through it.

Every command gets the store's path explicitly through ``--store``; nothing
looks for it in the environment or the working directory.

Operations are addressed by references: ``latest``, ``latest~N``,
``label:<name>``, an operation's id or a prefix of a name. Names are
compared by the times they hold, never as strings (:func:`key_time`,
:func:`operation_time`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, get_args

from longpole import report as reportfile
from longpole.cmake import snippets
from longpole.errors import StoreFormatError, UnknownReferenceError, UsageError
from longpole.jsonfields import FieldError, load_dataclass, load_object
from longpole.model import STORE_FORMAT_VERSION, Manifest, Tree
from longpole.report import Report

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

COMPILE_TRACE: Final = "compile-trace"
"""The folder CMake writes compile traces to; an operation keeps CMake's path."""

REPORTS: Final = "reports"
"""A key's reports, one folder per build."""

NO_BUILD: Final = "no-build"
"""The folder under the store's own ``reports/`` for the report of a store with no build."""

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


def _check_keep(keep: int | None) -> None:
    """Refuse a negative count, which would delete everything and more.

    Raises:
        ValueError: ``keep`` is negative.
    """
    if keep is not None and keep < 0:
        raise ValueError(f"keep must not be negative, got {keep}")


def _write_json(path: Path, document: object) -> None:
    """Write one JSON document with stable key order, atomically.

    Raises:
        OSError: The file cannot be written.
    """
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


class Store:
    """The store on disk: operations and reports by configure key.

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

    def resolve(
        self, ref: str, kinds: Sequence[OperationKind] = ALL_KINDS, *, noun: str = "operation"
    ) -> Operation:
        """Turn a reference into one operation of the given kinds.

        A reference is ``latest``, ``latest~N``, ``label:<x>``, an operation's id
        (:attr:`Operation.id`, as ``store show`` prints it), or a name or a unique prefix of
        one; the configure of a key is named by its key. ``noun`` is what the errors call the
        operations, so that a reference to a build says it found no build.

        Raises:
            UnknownReferenceError: Nothing matches, or a prefix matches more than one.
            StoreFormatError: ``label:`` met a manifest it cannot read.
        """
        found = self.operations(kinds)
        by_id = next((op for op in found if op.id == ref), None)
        if by_id is not None:
            return by_id
        names = [op.key if op.name is None else op.name for op in found]
        position = _pick(
            ref,
            names,
            lambda i: self.manifest(found[i]).labels,
            noun,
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
        window = self._window(build)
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

    def _window(self, build: Operation) -> list[Operation]:
        """The test runs and installs of a build's window, oldest first (:meth:`pass_for`)."""
        mine = sorted(self._operations_of(build.key, ("build", "test", "install")), key=_by_start)
        later = [op.started for op in mine if op.kind == "build" and op.started > build.started]
        closes = min(later, default=None)
        return [
            op
            for op in mine
            if op.kind != "build"
            and build.started <= op.started
            and (closes is None or op.started < closes)
        ]

    def prune_keys(
        self,
        *,
        keep: int | None = None,
        older_than: timedelta | None = None,
        keys: Sequence[str] = (),
    ) -> list[str]:
        """Delete whole keys: beyond the ``keep`` newest, older than ``older_than``, or named.

        A key's age is that of its newest operation. Returns the deleted keys, oldest first.

        Raises:
            ValueError: ``keep`` is negative.
        """
        _check_keep(keep)
        newest = {key: key_time(key) for key in self.keys()}
        for op in self.operations():
            newest[op.key] = max(newest[op.key], op.started)
        by_age = sorted(newest, key=lambda key: newest[key])
        doomed = set(keys)
        if keep is not None:
            doomed.update(by_age[: max(len(by_age) - keep, 0)])
        if older_than is not None:
            floor = datetime.now(UTC) - older_than
            doomed.update(key for key in by_age if newest[key] < floor)
        for key in doomed:
            shutil.rmtree(self.root / key, ignore_errors=True)
        return [key for key in by_age if key in doomed]

    def prune_build(self, build: Operation) -> list[str]:
        """Delete a build, its report, and the test runs and installs of its window.

        They go with it because they belong to its pass (:meth:`pass_for`); left alone, they
        would fall into the window of the build before it. Returns what was deleted, as store
        paths.
        """
        deleted: list[str] = []
        doomed = [build.path, build.key_dir / REPORTS / str(build.name)]
        doomed += [op.path for op in self._window(build)]
        for path in doomed:
            if path.is_dir():
                shutil.rmtree(path)
                deleted.append(path.relative_to(self.root).as_posix())
        return deleted

    def find_build(self, ref: str = "latest") -> Operation | None:
        """The build a reference names; ``None`` only for ``latest`` in a store with no build.

        Raises:
            UnknownReferenceError: Nothing matches, or a prefix matches more than one build.
            StoreFormatError: ``label:`` met a manifest it cannot read.
        """
        if ref == "latest" and not self.operations(("build",)):
            return None
        return self.resolve(ref, ("build",), noun="build")

    def report_path(self, build: Operation | None) -> Path:
        """Where the report of a build lies: ``<key>/reports/<build>/report.json``.

        The report of a store with no build lies in ``reports/no-build/`` at the top,
        which no key can collide with.
        """
        if build is None:
            return self.root / REPORTS / NO_BUILD / reportfile.REPORT_FILE
        return build.key_dir / REPORTS / str(build.name) / reportfile.REPORT_FILE

    def write_report(self, build: Operation | None, report: Report) -> Path:
        """Store the report of a build, replacing an earlier one atomically; returns its path.

        Raises:
            OSError: The store cannot be written.
        """
        path = self.report_path(build)
        path.parent.mkdir(parents=True, exist_ok=True)
        reportfile.write_report(path, report)
        return path

    def read_report(self, ref: str = "latest") -> Report:
        """Load the report of the build a reference names.

        Raises:
            UnknownReferenceError: The reference names no single build.
            UsageError: The build has no report yet; the message says what to run.
            ReportFormatError: The ``report.json`` cannot be read.
        """
        build = self.find_build(ref)
        path = self.report_path(build)
        if not path.is_file():
            if build is None:
                raise UsageError(f"no report in {self.root}; run `longpole analyze` first")
            raise UsageError(
                f"no report for build {build.id}; run `longpole analyze --build {build.name}` first"
            )
        return reportfile.read_report(path)
