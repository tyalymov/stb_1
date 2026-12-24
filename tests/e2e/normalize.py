"""Turn a report or a Perfetto trace into text that is the same on every run of one combination.

The e2e test compares this text with the expected file. Each rule below
removes something that changes from run to run while the build is the same;
everything else stays, including the order of lists. The rules:

- Paths. Every spelling of a path the caller names becomes its placeholder,
  such as ``<src>`` or ``<build>``, longest first so a nested path wins. A
  path under ``/tmp`` or ``/var`` also matches with ``/private`` in front,
  and the other way round, because macOS reports both. A match must end at a
  path boundary, so ``<build>`` never eats the start of ``build2``. The
  caller passes the resolved spelling of a symlinked tool as a second path.
- Masked by key, wherever the key is, unless the value is null: every
  ``*_ms`` (durations and wall-clock times), ``ts`` and ``dur`` (Perfetto
  times), ``started_at``, ``size``, ``size_bytes``, ``total_bytes`` and
  ``output_sizes`` (sizes differ by compiler and architecture),
  ``cpu_count`` (the machine), ``metrics`` (process time and memory, which
  Perfetto spreads over a slice's args, hence also every ``*_us`` and
  ``*_kib``), ``cmake_version``, ``tool_version`` and Perfetto's
  ``longpole`` (the versions that ran; the id names the CMake version).
- Store names. ``2026-12-24_18-34-50.0186_8b20b2`` and the like, the build
  and configure key names that appear in ``header`` and ``operation``,
  become ``<when>``.
- File API hashes. ``::@6890427a1f51a3e7e1df`` in action ids becomes
  ``::@<hash>``; the rest of the id stays.
- ``recommendation``: its numbers come from the core count and the times,
  so every number in it becomes ``<n>``.
- Order. ``core.sizes`` lists ``by_target`` and ``largest`` by byte size,
  which differs by compiler, so they are sorted after masking. Other lists
  keep their order: the launcher's sleeps make it stable.

The output is JSON with sorted keys, two spaces of indent and a final
newline. Normalizing it again gives the same text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import cast

MASKED = {
    "ts": "<us>",
    "dur": "<us>",
    "started_at": "<time>",
    "size": "<bytes>",
    "size_bytes": "<bytes>",
    "total_bytes": "<bytes>",
    "output_sizes": "<bytes>",
    "cpu_count": "<cpus>",
    "metrics": "<metrics>",
    "cmake_version": "<version>",
    "tool_version": "<version>",
    "longpole": "<version>",
}
MASKED_SUFFIXES = {"_ms": "<ms>", "_us": "<us>", "_kib": "<kib>"}
STORE_NAME = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.\d+(_[0-9a-f]{6})?")
FILE_API_HASH = re.compile(r"::@[0-9a-f]+")
NUMBER = re.compile(r"\d+(\.\d+)?")
SORTED_SIZE_LISTS = ("by_target", "largest")


def normalize(document: object, paths: Mapping[Path, str]) -> str:
    """The stable text of a parsed report or trace; ``paths`` maps each path to its placeholder."""
    spellings = _spellings(paths)
    normal = _walk(document, None, _path_pattern(spellings), spellings)
    _sort_sizes(normal)
    return json.dumps(normal, sort_keys=True, indent=2) + "\n"


def _spellings(paths: Mapping[Path, str]) -> dict[str, str]:
    spellings: dict[str, str] = {}
    for path, placeholder in paths.items():
        text = str(path)
        spellings[text] = placeholder
        if text.startswith("/private/"):
            spellings[text.removeprefix("/private")] = placeholder
        elif text.startswith(("/tmp/", "/var/")):
            spellings["/private" + text] = placeholder
    return spellings


def _path_pattern(spellings: Mapping[str, str]) -> re.Pattern[str] | None:
    if not spellings:
        return None
    longest_first = sorted(spellings, key=len, reverse=True)
    alternatives = "|".join(re.escape(spelling) for spelling in longest_first)
    # A path ends where a name cannot go on; a dot ends it too unless a name follows.
    return re.compile(rf"(?<![\w.-])(?:{alternatives})(?![\w-]|\.\w)")


def _walk(
    value: object, key: str | None, pattern: re.Pattern[str] | None, spellings: Mapping[str, str]
) -> object:
    if key is not None and value is not None:
        if key in MASKED:
            return MASKED[key]
        for suffix, token in MASKED_SUFFIXES.items():
            if key.endswith(suffix):
                return token
    if isinstance(value, dict):
        items = cast(dict[str, object], value).items()
        return {name: _walk(item, name, pattern, spellings) for name, item in items}
    if isinstance(value, list):
        return [_walk(item, None, pattern, spellings) for item in cast(list[object], value)]
    if isinstance(value, str):
        text = value
        if pattern is not None:
            text = pattern.sub(lambda match: spellings[match.group()], text)
        text = FILE_API_HASH.sub("::@<hash>", STORE_NAME.sub("<when>", text))
        if key == "recommendation":
            text = NUMBER.sub("<n>", text)
        return text
    return value


def _sort_sizes(document: object) -> None:
    """Sort the byte-size ordered lists of ``core.sizes`` in place, if the document has them."""
    data = _child(_child(_child(document, "sections"), "core.sizes"), "data")
    if not isinstance(data, dict):
        return
    table = cast(dict[str, object], data)
    for name in SORTED_SIZE_LISTS:
        items = table.get(name)
        if isinstance(items, list):
            table[name] = sorted(cast(list[object], items), key=_canonical)


def _child(value: object, key: str) -> object:
    return cast(dict[str, object], value).get(key) if isinstance(value, dict) else None


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True)
