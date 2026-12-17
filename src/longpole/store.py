"""Where captures live and how they are found again.

A store is a directory with one ``captures/<capture_id>/`` dump per capture,
one ``runs/<run_id>/run.json`` per assembled run, and nothing else. The
directory name is the only place the id is kept. Capture
ids start with the capture time to the millisecond, so listing the directory
in name order is listing the captures in capture order, and the newest
capture is the last name. Every command gets the store's path
explicitly through ``--store``; nothing looks for it in the environment or
the working directory.

A dump holds raw files and is parsed when read. The target graph of a build
capture comes from the configure before it: a ``postGenerate`` capture keeps a copy
of the File API reply, and :meth:`Store.read` finds the newest such copy
for the same tree captured no later than the capture being read.

Captures and runs are addressed by references: a full or prefix id, ``latest``,
``latest~N``, ``label:<name>``, or a path to the directory. Both kinds share
one resolver and one atomic writer.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from longpole import dump
from longpole import enriched as enrichedfile
from longpole import report as reportfile
from longpole import run as runfile
from longpole.cmake import snippets
from longpole.enriched import Enriched
from longpole.errors import (
    IndexFormatError,
    SnippetFormatError,
    UnknownReferenceError,
    UsageError,
)
from longpole.model import Capture, Manifest, capture_time
from longpole.report import Report
from longpole.run import Run

_T = TypeVar("_T")

_LATEST_PATTERN = re.compile(r"^latest(?:~(\d+))?$")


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
    """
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
        problem: Why the capture has no usable files (``core.cmake`` failed, or its
            index or snippets cannot be read), or ``None`` when it was fine.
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

        A dump whose manifest says ``core.cmake`` was fine but whose index or
        snippets cannot be read is summarised with a ``problem``, so one broken
        capture does not hide the others.

        Raises:
            DumpFormatError: The manifest is malformed.
        """
        manifest = dump.read_manifest(directory)
        step_count = 0  # no usable files, or core.cmake did not store the index
        show_only = False
        problem = dump.core_cmake_problem(manifest)
        if problem is None:
            try:
                paths = dump.read_index(directory).snippet_paths
                step_count = len(paths)
                if manifest.hook == "postCTest":
                    show_only = any(
                        snippets.read_snippet(path, validate_schema=False).show_only is True
                        for path in paths
                    )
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
    """

    run_id: str
    labels: tuple[str, ...]
    build_dir: str | None
    stages: tuple[str, ...]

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

        Raises:
            RunFormatError: A stored ``run.json`` cannot be read.
        """
        summaries: list[RunSummary] = []
        for path in self._run_dirs():
            header = runfile.read_run(path).run
            stages = ["assemble"]
            if (path / enrichedfile.ENRICHED_FILE).is_file():
                stages.append("enrich")
            if (path / reportfile.REPORT_FILE).is_file():
                stages.append("analyze")
            summaries.append(
                RunSummary(
                    run_id=path.name,
                    labels=header.labels,
                    build_dir=header.build_dir,
                    stages=tuple(stages),
                )
            )
        return summaries

    def resolve_run(self, ref: str) -> Path:
        """Turn a run reference into the run directory it names.

        Accepts what :meth:`resolve` does: an id or prefix, ``latest``,
        ``latest~N``, ``label:<name>`` or a path to a run directory.

        Raises:
            UnknownReferenceError: Nothing matches, or an id prefix matches more than one run.
            RunFormatError: ``label:`` is used and a stored ``run.json`` cannot be read.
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

    def read(self, ref: str) -> Capture:
        """Load and parse the capture a reference names, graph included when one applies.

        Raises:
            UnknownReferenceError: The reference names no single capture.
            DumpFormatError: The manifest on disk is malformed.
            IndexFormatError: The copied index is not v1 data.
            SnippetFormatError: A copied snippet is not v1 data.
            FileApiError: The File API reply that applies cannot be read.
        """
        directory = self.resolve(ref)
        manifest = dump.read_manifest(directory)
        reply = self.reply_for(directory.name, Path(manifest.build_dir))
        return dump.read_capture(directory, reply_from=reply)

    def reply_for(self, capture_id: str, build_dir: Path) -> Path | None:
        """The File API reply describing the tree as it was for a capture.

        A configure copies the reply into its own dump; a build does not,
        because the launcher that records its steps was written into the
        build system by that configure, and the graph did not change since.
        So the newest dump of the same tree captured no later than the capture,
        holding a reply, is the one.
        """
        for summary in reversed(self.summaries()):
            same_tree = summary.build_dir == str(build_dir)
            not_later = summary.capture_id <= capture_id
            candidate = dump.reply_dir(self.captures_dir / summary.capture_id)
            if same_tree and not_later and candidate.is_dir():
                return candidate
        return None

    def latest(self) -> Capture | None:
        """The newest stored capture."""
        summaries = self.summaries()
        if not summaries:
            return None
        return self.read(summaries[-1].capture_id)

    def pack(self, ref: str, into: Path) -> Path:
        """Archive one capture as ``<into>/<capture_id>.tar.zst``.

        Raises:
            UnknownReferenceError: The reference names no single capture.
        """
        directory = self.resolve(ref)
        return dump.pack(directory, into / f"{directory.name}{dump.ARCHIVE_SUFFIX}")

    def import_archive(self, archive: Path) -> Path:
        """Add a capture from an archive made by :meth:`pack`, possibly on another machine.

        This is how a CI job brings in the baseline capture it downloaded. The
        dump is extracted under ``captures/``, where its name places it in order.

        Raises:
            FileExistsError: A capture with the same id is already stored.
            DumpFormatError: The archive is not a single valid capture.
        """
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        return dump.unpack(archive, self.captures_dir)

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
