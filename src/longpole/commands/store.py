"""``longpole store``: what the store holds, by configure key.

Without an action the command lists the configure keys, oldest first, each
with its operations. ``prune`` deletes old keys, the builds beyond the newest
of each key with the test runs and installs that belong to them, and what it
is told to delete.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter, Token

from longpole import output
from longpole.errors import UsageError
from longpole.model import Manifest, Tree
from longpole.output import OutputFormat
from longpole.store import Operation, Store

log = logging.getLogger(__name__)

_NAME_WIDTH = len("2026-12-20_19-46-45.103")
"""Width of the name column, so the operations of every key line up."""

_AGE = re.compile(r"^(\d+)([mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}
_LONGEST = timedelta(days=36500)
"""The longest age taken; now minus a much longer one is before the year 1."""


def duration(text: str) -> timedelta:
    """Parse an age such as ``90m``, ``12h`` or ``7d``.

    Raises:
        ValueError: The text is not a number followed by m, h or d, or it is longer than
            100 years.
    """
    match = _AGE.match(text.strip())
    if match is None:
        raise ValueError(f"{text!r} is not an age like 90m, 12h or 7d")
    seconds = int(match[1]) * _UNIT_SECONDS[match[2]]
    if seconds > _LONGEST.total_seconds():
        raise ValueError(f"{text!r} is longer than 100 years (36500d)")
    return timedelta(seconds=seconds)


def _age(_type: type, tokens: list[Token]) -> timedelta:
    """Adapt :func:`duration` to the converter signature cyclopts calls.

    Raises:
        ValueError: The token is not an age.
    """
    return duration(tokens[0].value)


Age = Annotated[timedelta, Parameter(converter=_age, metavar="AGE")]
"""``--older-than AGE``."""

Output = Annotated[
    OutputFormat,
    Parameter(name="--output-format", help="text (the default) for a terminal, json for a program"),
]
"""``--output-format FORMAT``, which the listing and ``prune`` share."""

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
        store: Store to list. Write a store named prune as ./prune: the bare word is the
            action.
        output_format: text, or json for a program.

    Raises:
        StoreFormatError: A manifest or a tree.json is malformed.
    """
    opened = Store(store)
    found = [(op, opened.manifest(op)) for op in opened.operations()]
    listing = [
        _Key(
            key=key,
            tree=opened.tree(key),
            operations=[(op, manifest) for op, manifest in found if op.key == key],
        )
        for key in opened.keys()  # noqa: SIM118 -- a Store, not a dict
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

    The rules add up: --keep-builds and --older-than always apply, with their defaults when
    not given, so 'store prune STORE --build X' also deletes what those defaults hit. A
    build takes with it the test runs and installs that started after it and before the
    next build of its key; configures stay. Every reference is resolved before anything is
    deleted. What went is printed, one store path per line. A folder that cannot be
    deleted, or a key with a .staging-* folder, is named on standard error and makes the
    exit code 1; the prune goes on with the rest. A capture writes into that folder, and a
    killed one leaves it behind: remove it when no capture runs.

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
    builds = [opened.resolve_build(ref) for ref in build]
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
