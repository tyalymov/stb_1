"""``longpole store``: what the store holds, by configure key.

Without an action the command lists the configure keys, oldest first, each
with its operations. ``prune`` deletes whole keys, or a build with the test
runs and installs that belong to it.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass

from cyclopts import App

from longpole import output
from longpole.commands.options import DEFAULT_STORE, Age, Output, StorePath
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
def list_store(
    *,
    store: StorePath = DEFAULT_STORE,
    label: str | None = None,
    output_format: Output = "text",
) -> int:
    """List the configure keys in the store, oldest first, with their operations.

    Args:
        store: Store to list.
        label: Only operations carrying this label.
        output_format: text, or json for a program.

    Raises:
        StoreFormatError: A manifest or a tree.json is malformed.
    """
    opened = Store(store)
    found = [(op, opened.manifest(op)) for op in opened.operations()]
    keys = opened.keys()
    if label is not None:
        found = [(op, manifest) for op, manifest in found if label in manifest.labels]
        keys = [key for key in keys if any(op.key == key for op, _ in found)]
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
    *,
    store: StorePath = DEFAULT_STORE,
    build: tuple[str, ...] = (),
    key: tuple[str, ...] = (),
    keep: int | None = None,
    older_than: Age = None,
    output_format: Output = "text",
) -> int:
    """Delete whole configure keys, or a build with what belongs to it.

    Every reference is resolved before anything is deleted. A build takes with it the test
    runs and installs that started after it and before the next build of its key, so they
    are never handed to the build before it.

    Args:
        store: Store to prune.
        build: Delete a build and the test runs and installs after it: latest, latest~N,
            label:<name>, its id or a prefix of its UTC start; may be repeated.
        key: Delete a whole key: latest, latest~N or a prefix of it; may be repeated.
        keep: Keep only the N newest keys; a key is as new as its newest operation.
        older_than: Delete keys whose newest operation is older than AGE, e.g. 90d.
        output_format: text, or json for a program.

    Raises:
        UsageError: Nothing to delete was named, or --keep is negative.
        UnknownReferenceError: A reference names no single build or key.
    """
    if not (build or key or keep is not None or older_than is not None):
        raise UsageError("store prune: give --build REF, --key REF, --keep N or --older-than AGE")
    if keep is not None and keep < 0:
        raise UsageError("store prune: --keep must not be negative")
    opened = Store(store)
    builds = [opened.resolve(ref, ("build",), noun="build") for ref in build]
    keys = [opened.resolve_key(ref) for ref in key]
    deleted = [path for found in builds for path in opened.prune_build(found)]
    deleted += opened.prune_keys(keep=keep, older_than=older_than, keys=keys)
    output.result(deleted, output_format, text="\n".join)
    log.info("deleted %d item(s) from %s", len(deleted), store)
    return 0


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
