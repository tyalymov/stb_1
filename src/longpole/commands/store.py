"""``longpole store``: what the store holds, by configure key.

Without an action the command lists the configure keys, oldest first, each
with its operations. ``prune`` deletes what is older than an age.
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
    if not opened.keys():
        log.warning("nothing in %s", opened.root)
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
        text=lambda entries: "\n".join(map(_key_lines, entries)),
        data=lambda entries: [_key_document(entry) for entry in entries],
    )
    return 0


@app.command
def prune(
    store: Path,
    /,
    *,
    older_than: Age = timedelta(days=30),
    output_format: Output = "text",
) -> int:
    """Delete what is older than an age.

    Every build, test run and install that started longer than AGE ago goes. A configure
    stays while its key holds something newer; a key with nothing newer goes whole. What
    went is printed, one store path per line. A folder that cannot be deleted, or a key
    with a .staging-* folder, is named on standard error and makes the exit code 1; the
    prune goes on with the rest. A capture writes into that folder, and a killed one leaves
    it behind: remove it when no capture runs.

    Args:
        store: Store to prune.
        older_than: Delete what is older than AGE, such as 90d, 12h or 30m, up to 36500d
            (default: 30d).
        output_format: text, or json for a program.
    """
    opened = Store(store)
    if not opened.keys():
        log.warning("nothing in %s", opened.root)
    pruned = opened.prune(older_than)
    output.result(list(pruned.deleted), output_format, text="\n".join)
    for failure in pruned.failed:
        log.error("not deleted: %s", failure)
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
