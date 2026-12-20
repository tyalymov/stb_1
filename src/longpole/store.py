"""Where captures live and how they are found again.

A store is a directory with one ``captures/<capture_id>/`` dump per capture,
one ``runs/<run_id>/run.json`` per assembled run, and nothing else. The
directory name is the only place the id is kept. Capture
ids start with the capture time to the millisecond, so listing the directory
in name order is listing the captures in capture order, and the newest
capture is the last name. Every command gets the store's path
explicitly through ``--store``; nothing looks for it in the environment or
the working directory.

A dump holds raw files; ``assemble`` reads them into a run.

Captures and runs are addressed by references: a full or prefix id, ``latest``,
``latest~N``, ``label:<name>``, or a path to the directory. Both kinds share
one resolver and one atomic writer.

Configure keys and operation names are UTC times in a readable form, made and
read back by :func:`configure_key`, :func:`operation_name`, :func:`key_time` and
:func:`operation_time`.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, TypeVar

from longpole import dump
from longpole import enriched as enrichedfile
from longpole import report as reportfile
from longpole import run as runfile
from longpole.cmake import snippets
from longpole.enriched import Enriched
from longpole.errors import (
    IndexFormatError,
    RunFormatError,
    SnippetFormatError,
    UnknownReferenceError,
    UsageError,
)
from longpole.model import Manifest, capture_time
from longpole.report import Report
from longpole.run import Run

_T = TypeVar("_T")

_LATEST_PATTERN = re.compile(r"^latest(?:~(\d+))?$")

OperationKind = Literal["configure", "build", "test", "install", "other"]
"""What an operation under a configure key is; also the name of the folder it lies in."""

_CONTENT_NAME = re.compile(r"^content/cmake-(\d{4}-\d{2}-\d{2})T(\d{2}-\d{2}-\d{2})-(\d{4})\.json$")
_KEY_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(\d{4})_[0-9a-f]{6}$")
_OPERATION_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(\d{3})(?:-\d+)?$")
_SECONDS = "%Y-%m-%d_%H-%M-%S"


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


def _resolve(
    ref: str,
    entries: Sequence[tuple[str, tuple[str, ...]]],
    directory: Path,
    marker: str,
    noun: str,
) -> Path:
    """Turn a reference into a directory under ``directory``.

    ``entries`` are the ids and labels of what is stored, oldest first.
    A reference that is itself a directory holding ``marker`` is returned as is.

    Raises:
        UnknownReferenceError: Nothing matches, or an id prefix matches more than one.
    """
    as_path = Path(ref)
    if as_path.is_dir() and (as_path / marker).is_file():
        return as_path
    newest_first = list(reversed(entries))
    latest = _LATEST_PATTERN.match(ref)
    if latest:
        back = int(latest.group(1) or 0)
        if back >= len(entries):
            raise UnknownReferenceError(f"{ref}: the store has only {len(entries)} {noun}(s)")
        return directory / newest_first[back][0]
    if ref.startswith("label:"):
        wanted = ref[len("label:") :]
        for entry_id, labels in newest_first:
            if wanted in labels:
                return directory / entry_id
        raise UnknownReferenceError(f"no {noun} labelled {wanted!r}")
    matches = [entry_id for entry_id, _ in entries if entry_id.startswith(ref)]
    if len(matches) == 1:
        return directory / matches[0]
    if not matches:
        raise UnknownReferenceError(f"no {noun} matches {ref!r}")
    raise UnknownReferenceError(f"{ref!r} is ambiguous: {', '.join(matches)}")


def _prune(
    directory: Path, ids: Sequence[str], keep: int | None, older_than: timedelta | None
) -> list[str]:
    """Delete the entries of ``directory`` beyond the ``keep`` newest or older than ``older_than``.

    ``ids`` are the stored ids, oldest first; their time is read from the id. Returns the
    deleted ids, sorted.

    Raises:
        ValueError: ``keep`` is negative, which would delete everything and more.
    """
    if keep is not None and keep < 0:
        raise ValueError(f"keep must not be negative, got {keep}")
    doomed: set[str] = set()
    if keep is not None and keep < len(ids):
        doomed.update(ids[: len(ids) - keep])
    if older_than is not None:
        floor = datetime.now(UTC) - older_than
        doomed.update(entry for entry in ids if capture_time(entry) < floor)
    for entry in doomed:
        shutil.rmtree(directory / entry, ignore_errors=True)
    return sorted(doomed)


def _write_dir(parent: Path, name: str, noun: str, fill: Callable[[Path], None]) -> Path:
    """Create ``parent/name`` atomically: ``fill`` writes into a staging directory.

    The staging directory is renamed into place only after ``fill`` returns, so
    a crash mid-write never leaves a half-written directory under ``parent``.

    Raises:
        FileExistsError: ``parent/name`` already exists.
        OSError: A file cannot be written.
    """
    final = parent / name
    if final.exists():
        raise FileExistsError(f"{noun} {name} already exists in {parent.parent}")
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".tmp-{name}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()
    try:
        fill(staging)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    staging.rename(final)
    return final


@dataclass(frozen=True, kw_only=True)
class CaptureSummary:
    """What listing and resolving need from a capture, read from its manifest and index.

    Attributes:
        capture_id: Store id of the capture, the name of its directory.
        hook: Hook that produced the capture.
        build_dir: Build tree the capture came from.
        labels: The capture's labels.
        step_count: Number of snippets the index listed; 0 when there are no usable files.
        problem: Why the capture has no usable files (its index or snippets
            cannot be read), or ``None`` when it was fine.
        show_only: A ``postCTest`` capture of ``ctest -N``, which lists tests and runs none.
    """

    capture_id: str
    hook: str
    build_dir: str
    labels: tuple[str, ...]
    step_count: int
    problem: str | None
    show_only: bool = False

    @property
    def created_at(self) -> datetime:
        """Capture time, read from the id."""
        return capture_time(self.capture_id)

    @classmethod
    def read(cls, directory: Path) -> CaptureSummary:
        """Summarise a dump on disk.

        A dump whose index or snippets cannot be read is summarised with a
        ``problem``, so one broken capture does not hide the others.

        Raises:
            DumpFormatError: The manifest is malformed.
        """
        manifest = dump.read_manifest(directory)
        step_count = 0
        show_only = False
        problem: str | None = None
        try:
            paths = dump.read_index(directory).snippet_paths
            step_count = len(paths)
            if manifest.hook == "postCTest":
                show_only = any(snippets.read_show_only(path) for path in paths)
        except (OSError, IndexFormatError, SnippetFormatError) as exc:
            problem = f"index or snippets unreadable: {exc}"
            step_count = 0
        return cls(
            capture_id=directory.name,
            hook=manifest.hook,
            build_dir=manifest.build_dir,
            labels=manifest.labels,
            step_count=step_count,
            problem=problem,
            show_only=show_only,
        )


@dataclass(frozen=True, kw_only=True)
class RunSummary:
    """What listing and resolving need from a run, read from the header of its ``run.json``.

    Attributes:
        run_id: Store id of the run, the name of its directory.
        labels: The run's labels.
        build_dir: Build tree of the run, or ``None`` for a run without captures.
        stages: The stages that have written their file: ``assemble``, ``enrich``, ``analyze``.
        problem: Why the ``run.json`` cannot be read, or ``None`` when it was fine; the
            labels and the build tree are then empty.
    """

    run_id: str
    labels: tuple[str, ...]
    build_dir: str | None
    stages: tuple[str, ...]
    problem: str | None = None

    @property
    def created_at(self) -> datetime:
        """Assemble time, read from the id."""
        return capture_time(self.run_id)


class Store:
    """Dumps on disk, addressable by reference.

    Attributes:
        root: The store directory.
    """

    root: Path

    def __init__(self, root: Path) -> None:
        """Open a store; nothing is created until the first write."""
        self.root = root

    @property
    def captures_dir(self) -> Path:
        """Directory holding one subdirectory per capture."""
        return self.root / "captures"

    def write(self, capture_id: str, fill: Callable[[Path], Manifest]) -> Path:
        """Store a capture under ``captures/<capture_id>``; ``fill`` writes its files.

        ``fill`` gets an empty staging directory, writes ``raw/`` into it and
        returns the manifest, which is written last. The directory is renamed
        into place only then, so a crash mid-write never leaves a half dump
        under ``captures/``.

        Raises:
            FileExistsError: A capture with that id is already stored.
            OSError: A file cannot be copied or the store cannot be written.
        """

        def fill_dump(staging: Path) -> None:
            dump.write_manifest(staging, fill(staging))

        return _write_dir(self.captures_dir, capture_id, "capture", fill_dump)

    @property
    def runs_dir(self) -> Path:
        """Directory holding one subdirectory per assembled run."""
        return self.root / "runs"

    def write_run(self, run: Run) -> Path:
        """Store a run under ``runs/<its id>/run.json``, atomically.

        Raises:
            FileExistsError: A run with that id is already stored.
            OSError: The store cannot be written.
        """
        return _write_dir(
            self.runs_dir, run.run.id, "run", lambda staging: runfile.write_run(staging, run)
        )

    def write_enriched(self, run_id: str, enriched: Enriched) -> Path:
        """Store ``enriched.json`` in the run's directory, replacing an earlier one atomically.

        Raises:
            FileNotFoundError: The store has no run with this id.
            OSError: The store cannot be written.
        """
        return self._replace_in_run(
            run_id, enrichedfile.ENRICHED_FILE, enrichedfile.write_enriched, enriched
        )

    def read_enriched(self, ref: str) -> Enriched:
        """Load the enriched run a reference names.

        Raises:
            UnknownReferenceError: The reference names no single run.
            UsageError: The run has not been enriched.
            EnrichedFormatError: The ``enriched.json`` cannot be read.
        """
        directory = self.resolve_run(ref)
        try:
            return enrichedfile.read_enriched(directory)
        except FileNotFoundError:
            raise UsageError(
                f"run {directory.name} has no enriched.json; "
                f"run `longpole enrich {directory.name}` first"
            ) from None

    def write_report(self, run_id: str, report: Report) -> Path:
        """Store ``report.json`` in the run's directory, replacing an earlier one atomically.

        Raises:
            FileNotFoundError: The store has no run with this id.
            OSError: The store cannot be written.
        """
        return self._replace_in_run(run_id, reportfile.REPORT_FILE, reportfile.write_report, report)

    def read_report(self, ref: str) -> Report:
        """Load the report a reference names.

        Raises:
            UnknownReferenceError: The reference names no single run.
            UsageError: The run has no report yet.
            ReportFormatError: The ``report.json`` cannot be read.
        """
        directory = self.resolve_run(ref)
        try:
            return reportfile.read_report(directory)
        except FileNotFoundError:
            raise UsageError(
                f"run {directory.name} has no report; run `longpole analyze {directory.name}` first"
            ) from None

    def _replace_in_run(
        self, run_id: str, name: str, write: Callable[[Path, _T], None], document: _T
    ) -> Path:
        """Put one stage's file into a run's directory, atomically.

        ``write`` fills a private staging directory, and the file is renamed
        into place, so a reader never sees half a file.

        Raises:
            FileNotFoundError: The store has no run with this id.
            OSError: The store cannot be written.
        """
        directory = self.runs_dir / run_id
        if not (directory / runfile.RUN_FILE).is_file():
            raise FileNotFoundError(f"run {run_id} is not in the store {self.root}")
        # Unique, so two writers of one run cannot write into each other's staging.
        staging = Path(
            tempfile.mkdtemp(prefix=f".tmp-{Path(name).stem}-{run_id}-", dir=self.runs_dir)
        )
        try:
            write(staging, document)
            final = directory / name
            (staging / name).replace(final)
            return final
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def run_summaries(self) -> list[RunSummary]:
        """Every stored run, oldest first, by directory name.

        A run whose ``run.json`` cannot be read is summarised with a ``problem``,
        so one broken run does not hide the others.
        """
        summaries: list[RunSummary] = []
        for path in self._run_dirs():
            try:
                header = runfile.read_run(path).run
            except RunFormatError as exc:
                summaries.append(
                    RunSummary(
                        run_id=path.name,
                        labels=(),
                        build_dir=None,
                        stages=self.run_stages(path),
                        problem=str(exc),
                    )
                )
                continue
            summaries.append(
                RunSummary(
                    run_id=path.name,
                    labels=header.labels,
                    build_dir=header.build_dir,
                    stages=self.run_stages(path),
                )
            )
        return summaries

    def run_stages(self, directory: Path) -> tuple[str, ...]:
        """The stages that have written their file into a run directory, in pipeline order."""
        stages = ["assemble"]
        if (directory / enrichedfile.ENRICHED_FILE).is_file():
            stages.append("enrich")
        if (directory / reportfile.REPORT_FILE).is_file():
            stages.append("analyze")
        return tuple(stages)

    def resolve_stored_run(self, ref: str) -> Path:
        """Like :meth:`resolve_run`, but a directory must be one of this store's runs.

        Raises:
            UnknownReferenceError: Nothing matches, or an id prefix matches more than one run.
            UsageError: ``ref`` is a directory outside the store.
        """
        directory = self.resolve_run(ref)
        if directory.resolve().parent != self.runs_dir.resolve():
            raise UsageError(f"run {ref}: a run must be in the store {self.root}")
        return directory

    def resolve_run(self, ref: str) -> Path:
        """Turn a run reference into the run directory it names.

        Accepts what :meth:`resolve` does: an id or prefix, ``latest``,
        ``latest~N``, ``label:<name>`` or a path to a run directory.

        Raises:
            UnknownReferenceError: Nothing matches, or an id prefix matches more than one run.
        """
        # Only a label lives inside run.json; every other form is settled by the
        # directory names, so a store of many runs is not parsed to find the latest.
        if ref.startswith("label:"):
            entries = [(summary.run_id, summary.labels) for summary in self.run_summaries()]
        else:
            entries = [(path.name, ()) for path in self._run_dirs()]
        return _resolve(ref, entries, self.runs_dir, runfile.RUN_FILE, "run")

    def read_run(self, ref: str) -> Run:
        """Load the run a reference names.

        Raises:
            UnknownReferenceError: The reference names no single run.
            RunFormatError: The ``run.json`` cannot be read.
        """
        return runfile.read_run(self.resolve_run(ref))

    def summaries(self) -> list[CaptureSummary]:
        """Every stored capture, oldest first, by directory name."""
        return [CaptureSummary.read(path) for path in self._capture_dirs()]

    def list(
        self,
        *,
        build_dir: Path | None = None,
        label: str | None = None,
        since: datetime | None = None,
    ) -> list[CaptureSummary]:
        """Select stored captures."""
        selected = self.summaries()
        if build_dir is not None:
            wanted = str(build_dir)
            selected = [summary for summary in selected if summary.build_dir == wanted]
        if label is not None:
            selected = [summary for summary in selected if label in summary.labels]
        if since is not None:
            selected = [summary for summary in selected if summary.created_at >= since]
        return selected

    def resolve(self, ref: str) -> Path:
        """Turn a capture reference into the dump directory it names.

        Raises:
            UnknownReferenceError: Nothing matches, or an id prefix matches more
                than one capture.
        """
        entries = [(summary.capture_id, summary.labels) for summary in self.summaries()]
        return _resolve(ref, entries, self.captures_dir, dump.MANIFEST, "capture")

    def prune(self, *, keep: int | None = None, older_than: timedelta | None = None) -> list[str]:
        """Delete captures beyond the ``keep`` newest or older than ``older_than``."""
        ids = [summary.capture_id for summary in self.summaries()]
        return _prune(self.captures_dir, ids, keep, older_than)

    def prune_runs(
        self, *, keep: int | None = None, older_than: timedelta | None = None
    ) -> list[str]:
        """Delete runs beyond the ``keep`` newest or older than ``older_than``.

        Captures are left alone: a run can be assembled from them again.
        """
        ids = [path.name for path in self._run_dirs()]
        return _prune(self.runs_dir, ids, keep, older_than)

    def _run_dirs(self) -> list[Path]:
        """Run directories under ``runs/``, ignoring staging leftovers."""
        if not self.runs_dir.is_dir():
            return []
        return sorted(
            path
            for path in self.runs_dir.iterdir()
            if path.is_dir()
            and not path.name.startswith(".")
            and (path / runfile.RUN_FILE).is_file()
        )

    def _capture_dirs(self) -> list[Path]:
        """Dump directories under ``captures/``, ignoring staging leftovers."""
        if not self.captures_dir.is_dir():
            return []
        return sorted(
            path
            for path in self.captures_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".") and (path / dump.MANIFEST).is_file()
        )
