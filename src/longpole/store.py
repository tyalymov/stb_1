"""Where run dumps live and how they are found again.

A store is a directory with one ``runs/<run_id>/`` dump per run and
nothing else. Run ids start with the capture time to the millisecond, so
listing the directory in name order is listing the runs in capture order,
and the newest run is the last name. Every command gets the store's path
explicitly through ``--store``; nothing looks for it in the environment or
the working directory.

A dump holds raw files and is parsed when read. The target graph of a build
run comes from the configure before it: a ``postGenerate`` run keeps a copy
of the File API reply, and :meth:`RunStore.read` finds the newest such copy
for the same tree captured no later than the run being read.

Runs are addressed by references: a full or prefix id, ``latest``,
``latest~N``, ``label:<name>``, or
a path to a dump directory.
"""

from __future__ import annotations

import re
import secrets
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from longpole import dump
from longpole.errors import UnknownRunError
from longpole.model import Manifest, Run

_LATEST_PATTERN = re.compile(r"^latest(?:~(\d+))?$")


@dataclass(frozen=True, kw_only=True)
class RunSummary:
    """What listing and resolving need from a run, read from its manifest and index.

    Attributes:
        run_id: Store id of the run.
        created_at: Capture time, ISO 8601 UTC.
        hook: Hook that produced the run.
        build_dir: Build tree the run came from.
        labels: The run's labels.
        step_count: Number of snippets the index listed.
    """

    run_id: str
    created_at: str
    hook: str
    build_dir: str
    labels: tuple[str, ...]
    step_count: int

    @classmethod
    def read(cls, directory: Path) -> RunSummary:
        """Summarise a dump on disk.

        Raises:
            DumpFormatError: The manifest is malformed.
            IndexFormatError: The copied index is not v1 data.
        """
        manifest = dump.read_manifest(directory)
        return cls(
            run_id=manifest.run_id,
            created_at=manifest.created_at,
            hook=manifest.hook,
            build_dir=manifest.build_dir,
            labels=manifest.labels,
            step_count=len(dump.read_index(directory).snippet_paths),
        )


def new_run_id(now: datetime) -> str:
    """Make a run id that sorts by capture time: ``20261031T140557.123Z-5d3136``.

    Milliseconds matter: a build and the ctest run right after it are often
    captured within the same second, and the name alone has to order them.
    """
    stamp = now.strftime("%Y%m%dT%H%M%S") + f".{now.microsecond // 1000:03d}Z"
    return f"{stamp}-{secrets.token_hex(3)}"


class RunStore:
    """Dumps on disk, addressable by reference.

    Attributes:
        root: The store directory.
    """

    root: Path

    def __init__(self, root: Path) -> None:
        """Open a store; nothing is created until the first write."""
        self.root = root

    @property
    def runs_dir(self) -> Path:
        """Directory holding one subdirectory per run."""
        return self.root / "runs"

    def write(
        self,
        manifest: Manifest,
        *,
        index: Path,
        snippets: Iterable[Path],
        reply_dir: Path | None = None,
    ) -> Path:
        """Store a run from CMake's files and a manifest.

        The dump is written to a temporary directory and renamed into place,
        so a crash mid-write never leaves a half dump under ``runs/``.

        Raises:
            FileExistsError: A run with that id is already stored.
            OSError: A file cannot be copied or the store cannot be written.
        """
        run_id = manifest.run_id
        final = self.runs_dir / run_id
        if final.exists():
            raise FileExistsError(f"run {run_id} already exists in {self.root}")
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        staging = self.runs_dir / f".tmp-{run_id}"
        if staging.exists():
            shutil.rmtree(staging)
        dump.write_dump(staging, manifest, index=index, snippets=snippets, reply_dir=reply_dir)
        staging.rename(final)
        return final

    def summaries(self) -> list[RunSummary]:
        """Every stored run, oldest first, by directory name."""
        return [RunSummary.read(path) for path in self._run_dirs()]

    def list(
        self,
        *,
        build_dir: Path | None = None,
        label: str | None = None,
        since: datetime | None = None,
    ) -> list[RunSummary]:
        """Select stored runs."""
        selected = self.summaries()
        if build_dir is not None:
            wanted = str(build_dir)
            selected = [summary for summary in selected if summary.build_dir == wanted]
        if label is not None:
            selected = [summary for summary in selected if label in summary.labels]
        if since is not None:
            floor = since.astimezone(UTC).isoformat()
            selected = [summary for summary in selected if summary.created_at >= floor]
        return selected

    def resolve(self, ref: str) -> Path:
        """Turn a run reference into the dump directory it names.

        Raises:
            UnknownRunError: Nothing matches, or an id prefix matches more
                than one run.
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
                raise UnknownRunError(f"{ref}: the store has only {len(summaries)} run(s)")
            return self.runs_dir / newest_first[back].run_id
        if ref.startswith("label:"):
            wanted = ref[len("label:") :]
            for summary in newest_first:
                if wanted in summary.labels:
                    return self.runs_dir / summary.run_id
            raise UnknownRunError(f"no run labelled {wanted!r}")
        matches = [summary for summary in summaries if summary.run_id.startswith(ref)]
        if len(matches) == 1:
            return self.runs_dir / matches[0].run_id
        if not matches:
            raise UnknownRunError(f"no run matches {ref!r}")
        raise UnknownRunError(f"{ref!r} is ambiguous: {', '.join(m.run_id for m in matches)}")

    def read(self, ref: str) -> Run:
        """Load and parse the run a reference names, graph included when one applies.

        Raises:
            UnknownRunError: The reference names no single run.
            DumpFormatError: The manifest on disk is malformed.
            IndexFormatError: The copied index is not v1 data.
            SnippetFormatError: A copied snippet is not v1 data.
            FileApiError: The File API reply that applies cannot be read.
        """
        directory = self.resolve(ref)
        manifest = dump.read_manifest(directory)
        return dump.read_run(directory, reply_from=self.reply_for(manifest))

    def reply_for(self, manifest: Manifest) -> Path | None:
        """The File API reply describing the tree as it was for a run.

        A configure copies the reply into its own dump; a build does not,
        because the launcher that records its steps was written into the
        build system by that configure, and the graph did not change since.
        So the newest dump of the same tree captured no later than the run,
        holding a reply, is the one.
        """
        for summary in reversed(self.summaries()):
            same_tree = summary.build_dir == manifest.build_dir
            not_later = summary.created_at <= manifest.created_at
            candidate = dump.reply_dir(self.runs_dir / summary.run_id)
            if same_tree and not_later and candidate.is_dir():
                return candidate
        return None

    def latest(self) -> Run | None:
        """The newest stored run."""
        summaries = self.summaries()
        if not summaries:
            return None
        return self.read(summaries[-1].run_id)

    def pack(self, ref: str, into: Path) -> Path:
        """Archive one run as ``<into>/<run_id>.tar.zst``.

        Raises:
            UnknownRunError: The reference names no single run.
        """
        directory = self.resolve(ref)
        return dump.pack(directory, into / f"{directory.name}{dump.ARCHIVE_SUFFIX}")

    def import_archive(self, archive: Path) -> Path:
        """Add a run from an archive made by :meth:`pack`, possibly on another machine.

        This is how a CI job brings in the baseline run it downloaded. The
        dump is extracted under ``runs/``, where its name places it in order.

        Raises:
            FileExistsError: A run with the same id is already stored.
            DumpFormatError: The archive is not a single valid run dump.
        """
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        return dump.unpack(archive, self.runs_dir)

    def prune(self, *, keep: int | None = None, older_than: timedelta | None = None) -> list[str]:
        """Delete runs beyond the ``keep`` newest or older than ``older_than``."""
        summaries = self.summaries()
        doomed: set[str] = set()
        if keep is not None and keep < len(summaries):
            doomed.update(summary.run_id for summary in summaries[: len(summaries) - keep])
        if older_than is not None:
            floor = (datetime.now(UTC) - older_than).isoformat()
            doomed.update(s.run_id for s in summaries if s.created_at < floor)
        for run_id in doomed:
            shutil.rmtree(self.runs_dir / run_id, ignore_errors=True)
        return sorted(doomed)

    def _run_dirs(self) -> list[Path]:
        """Dump directories under ``runs/``, ignoring staging leftovers."""
        if not self.runs_dir.is_dir():
            return []
        return sorted(
            path
            for path in self.runs_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".") and (path / dump.MANIFEST).is_file()
        )
