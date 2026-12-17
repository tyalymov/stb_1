"""Where captures live and how they are found again.

A store is a directory with one ``captures/<capture_id>/`` dump per capture and
nothing else. The directory name is the only place the id is kept. Capture
ids start with the capture time to the millisecond, so listing the directory
in name order is listing the captures in capture order, and the newest
capture is the last name. Every command gets the store's path
explicitly through ``--store``; nothing looks for it in the environment or
the working directory.

A dump holds raw files and is parsed when read. The target graph of a build
capture comes from the configure before it: a ``postGenerate`` capture keeps a copy
of the File API reply, and :meth:`Store.read` finds the newest such copy
for the same tree captured no later than the capture being read.

Captures are addressed by references: a full or prefix id, ``latest``,
``latest~N``, ``label:<name>``, or
a path to a dump directory.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from longpole import dump
from longpole.errors import UnknownReferenceError
from longpole.model import Capture, Manifest, capture_time

_LATEST_PATTERN = re.compile(r"^latest(?:~(\d+))?$")


@dataclass(frozen=True, kw_only=True)
class CaptureSummary:
    """What listing and resolving need from a capture, read from its manifest and index.

    Attributes:
        capture_id: Store id of the capture, the name of its directory.
        hook: Hook that produced the capture.
        build_dir: Build tree the capture came from.
        labels: The capture's labels.
        step_count: Number of snippets the index listed; 0 when ``core.cmake`` failed.
    """

    capture_id: str
    hook: str
    build_dir: str
    labels: tuple[str, ...]
    step_count: int

    @property
    def created_at(self) -> datetime:
        """Capture time, read from the id."""
        return capture_time(self.capture_id)

    @classmethod
    def read(cls, directory: Path) -> CaptureSummary:
        """Summarise a dump on disk.

        Raises:
            DumpFormatError: The manifest is malformed.
            FileNotFoundError: The manifest says ``core.cmake`` was fine but the index is missing.
            IndexFormatError: The copied index is not v1 data.
        """
        manifest = dump.read_manifest(directory)
        step_count = 0  # core.cmake did not store the index
        if dump.core_cmake_problem(manifest) is None:
            step_count = len(dump.read_index(directory).snippet_paths)
        return cls(
            capture_id=directory.name,
            hook=manifest.hook,
            build_dir=manifest.build_dir,
            labels=manifest.labels,
            step_count=step_count,
        )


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
        final = self.captures_dir / capture_id
        if final.exists():
            raise FileExistsError(f"capture {capture_id} already exists in {self.root}")
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        staging = self.captures_dir / f".tmp-{capture_id}"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        try:
            dump.write_manifest(staging, fill(staging))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        staging.rename(final)
        return final

    def summaries(self) -> list[CaptureSummary]:
        """Every stored capture, oldest first, by directory name."""
        return [CaptureSummary.read(path) for path in self._run_dirs()]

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
        as_path = Path(ref)
        if as_path.is_dir() and (as_path / dump.MANIFEST).is_file():
            return as_path
        summaries = self.summaries()
        newest_first = list(reversed(summaries))

        latest = _LATEST_PATTERN.match(ref)
        if latest:
            back = int(latest.group(1) or 0)
            if back >= len(summaries):
                raise UnknownReferenceError(
                    f"{ref}: the store has only {len(summaries)} capture(s)"
                )
            return self.captures_dir / newest_first[back].capture_id
        if ref.startswith("label:"):
            wanted = ref[len("label:") :]
            for summary in newest_first:
                if wanted in summary.labels:
                    return self.captures_dir / summary.capture_id
            raise UnknownReferenceError(f"no capture labelled {wanted!r}")
        matches = [summary for summary in summaries if summary.capture_id.startswith(ref)]
        if len(matches) == 1:
            return self.captures_dir / matches[0].capture_id
        if not matches:
            raise UnknownReferenceError(f"no capture matches {ref!r}")
        raise UnknownReferenceError(
            f"{ref!r} is ambiguous: {', '.join(m.capture_id for m in matches)}"
        )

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
        summaries = self.summaries()
        doomed: set[str] = set()
        if keep is not None and keep < len(summaries):
            doomed.update(summary.capture_id for summary in summaries[: len(summaries) - keep])
        if older_than is not None:
            floor = datetime.now(UTC) - older_than
            doomed.update(s.capture_id for s in summaries if s.created_at < floor)
        for capture_id in doomed:
            shutil.rmtree(self.captures_dir / capture_id, ignore_errors=True)
        return sorted(doomed)

    def _run_dirs(self) -> list[Path]:
        """Dump directories under ``captures/``, ignoring staging leftovers."""
        if not self.captures_dir.is_dir():
            return []
        return sorted(
            path
            for path in self.captures_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".") and (path / dump.MANIFEST).is_file()
        )
