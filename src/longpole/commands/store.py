"""``longpole store``: what the store holds, by configure key.

Without an action the command lists the configure keys, oldest first, each
with its operations. ``prune`` deletes old keys, the builds beyond the newest
of each key with the test runs and installs that belong to them, and what it
is told to delete.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path

from cyclopts import App

from longpole import output
from longpole.commands.options import Age, Output
from longpole.errors import UsageError
from longpole.model import Manifest, Tree
from longpole.store import Operation, Store

log = logging.getLogger(__name__)

_NAME_WIDTH = len("2026-12-20_19-46-45.103")
"""Width of the name column, so the operations of every key line up."""

app = App(
    name="store",
    help="List the store; 'store prune' deletes from it.",
)


@dataclass(frozen=True, kw_only=True)
class _Key:
    """One configure key of the listing and its operations, oldest first."""

    key: str
    tree: Tree | None
    operations: list[tuple[Operation, Manifest]]


@app.default
def list_store(store: Path, /, *, output_format: Output = "text") -> int:
    """List the configure keys in the store, oldest first, with their operations.

    Args:
        store: Store to list; a store at the path prune is given as ./prune, since
            'store prune' is the action.
        output_format: text, or json for a program.

    Raises:
        StoreFormatError: A manifest or a tree.json is malformed.
    """
    opened = Store(store)
    found = [(op, opened.manifest(op)) for op in opened.operations()]
    keys = opened.keys()
    listing = [
        _Key(
            key=key,
            tree=opened.tree(key),
            operations=[(op, manifest) for op, manifest in found if op.key == key],
        )
        for key in keys
    ]
    output.result(
        listing,
        output_format,
        text=lambda entries: "\n".join(map(_key_lines, entries)) or f"nothing in {opened.root}",
        data=lambda entries: [_key_document(entry) for entry in entries],
    )
    return 0


@app.command
def prune(
    store: Path,
    /,
    *,
    keep_builds: int = 20,
    older_than: Age = timedelta(days=30),
    build: tuple[str, ...] = (),
    key: tuple[str, ...] = (),
    output_format: Output = "text",
) -> int:
    """Delete old keys, the builds beyond the newest of each key, and what is named.

    The rules add up: whatever any rule hits is deleted. The defaults of --keep-builds and
    --older-than always apply, also with --build or --key: 'store prune STORE --build X'
    deletes X and also the keys and builds those defaults hit. A build takes
    with it the test runs and installs that started after it and before the next build of
    its key; configures stay. Every reference is resolved before anything is deleted. What
    went is printed, one store path per line. A folder that cannot be deleted, or a key a
    capture is writing into, is named on standard error and makes the exit code 1; the
    prune goes on with the rest.

    Args:
        store: Store to prune.
        keep_builds: In every key, keep the N newest builds and delete the rest with their
            test runs and installs (default: 20).
        older_than: Delete keys whose newest operation is older than AGE, such as 90d, 12h
            or 30m, up to 36500d (default: 30d).
        build: Delete a build with its test runs and installs: latest, latest~N,
            label:<name>, its id or a prefix of its UTC start; may be repeated.
        key: Delete a whole key: latest, latest~N or a prefix of it; may be repeated.
        output_format: text, or json for a program.

    Raises:
        UsageError: --keep-builds is negative.
        UnknownReferenceError: A reference names no single build or key.
    """
    if keep_builds < 0:
        raise UsageError("store prune: --keep-builds must not be negative")
    opened = Store(store)
    builds = [opened.resolve(ref, ("build",), noun="build") for ref in build]
    keys = [opened.resolve_key(ref) for ref in key]
    if not opened.keys():
        log.warning("nothing in %s", opened.root)
    pruned = opened.prune(keep_builds=keep_builds, older_than=older_than, builds=builds, keys=keys)
    output.result(list(pruned.deleted), output_format, text="\n".join)
    for failure in pruned.failed:
        log.warning("not deleted: %s", failure)
    log.info("deleted %d item(s) from %s", len(pruned.deleted), store)
    return 1 if pruned.failed else 0


def _key_lines(entry: _Key) -> str:
    """A key on one line with its tree, then one indented line per operation."""
    tree = entry.tree
    if tree is None:
        header = [entry.key, "(no tree.json)"]
    else:
        header = [entry.key, tree.build_dir, tree.generator or "", tree.cmake_version or ""]
    lines = ["  ".join(field for field in header if field)]
    for op, manifest in entry.operations:
        count = len(op.snippet_paths())
        fields = [
            op.kind.ljust(len("configure")),
            (op.name or "").ljust(_NAME_WIDTH),
            # Padded to the plural, so the labels line up after "1 snippet".
            f"{count:>5} snippet{'s' if count != 1 else ''}".ljust(len("    0 snippets")),
        ]
        if manifest.labels:
            fields.append(", ".join(manifest.labels))
        lines.append(("  " + "  ".join(fields)).rstrip())
    return "\n".join(lines)


def _key_document(entry: _Key) -> dict[str, object]:
    """A key, its tree and its operations, for JSON."""
    return {
        "key": entry.key,
        "tree": asdict(entry.tree) if entry.tree is not None else None,
        "operations": [
            {
                "id": op.id,
                "kind": op.kind,
                "name": op.name,
                "hook": manifest.hook,
                "labels": manifest.labels,
                "snippets": len(op.snippet_paths()),
            }
            for op, manifest in entry.operations
        ],
    }
