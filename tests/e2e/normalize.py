"""Turn the outputs of one combination into text that is the same on every run of it.

The e2e test compares this text with the expected file. Each rule below
removes something that changes from run to run while the build is the same;
everything else stays, including the order of lists and rows.

``normalize_text`` takes the answers of the queries on ``report.db``. The
queries select no times, sizes or versions, so it only applies the rules
for paths and File API hashes:

    build,compile:app::@6890427a1f51a3e7e1df:source:a.c,/tmp/x/src/a.c
    build,compile:app::@<hash>:source:a.c,<src>/a.c

``normalize`` takes a parsed ``report.json`` or Perfetto trace and applies
every rule. The rules:

- Paths. Every spelling of a path the caller names becomes its placeholder,
  such as ``<src>`` or ``<build>``, longest first so a nested path wins. A
  path under ``/tmp`` or ``/var`` also matches with ``/private`` in front,
  and the other way round, because macOS reports both. A match must end at a
  path boundary, so ``<build>`` never eats the start of ``build2``. It
  starts at a boundary too, or right after a one-letter option at the start
  of an argument, as in ``-I<build>``. An argument starts a string, or
  follows a space, a quote, a comma or a semicolon, since a query joins the
  words of a command line into one value. The caller passes the resolved
  spelling of a symlinked tool as a second path.
- Masked by key, wherever the key is, unless the value is null: every
  ``*_ms`` (durations and wall-clock times), ``ts`` and ``dur`` (Perfetto
  times), ``started_at``, ``size``, ``size_bytes``, ``total_bytes`` and
  ``output_sizes`` (sizes differ by compiler and architecture),
  ``cpu_count`` (the machine), Perfetto's ``*_us`` and ``*_kib`` (process
  time and memory, spread over a slice's args), ``cmake_version``,
  ``tool_version`` and Perfetto's ``longpole`` (the versions that ran; the
  id names the CMake version, and the runner checks it before normalizing).
- ``metrics`` is masked even when it is null. CMake 4.3 and 4.4 write null
  and 4.5 writes numbers, so without this every report would need one
  expected file per CMake version. Perfetto has no such key: its args show
  the numbers or leave them out, so a trace still tells the versions apart.
- Store names. ``2026-12-24_18-34-50.0186_8b20b2`` and the like, the build
  and configure key names that appear in ``header`` and ``operation``,
  become ``<when>``.
- File API hashes. ``::@6890427a1f51a3e7e1df`` in action ids becomes
  ``::@<hash>``; the rest of the id stays.
- Target edge numbers. ``target_edge:10`` becomes ``target_edge:<n>``. The
  number is an index into the target edges, which follow the order of
  CMake's ``dependencies`` arrays, and CMake does not keep that order from
  one configure to the next: chain's ``c`` listed ``a`` then ``b`` in most
  runs and ``b`` then ``a`` in a few. The reason text still names the edge.
- ``recommendation``: its numbers come from the core count and the times,
  so every number in it becomes ``<n>``.
- ``peak_parallelism`` and ``average_parallelism`` become ``<parallelism>``.
  Every e2e build runs on one job, yet CMake's records sometimes show two
  steps overlapping by a few milliseconds, which made the peak 2 and the
  average 1.0004 in one run of four. The unit tests of ``core.utilization``
  pin how they are computed.
- Plugin versions. The ``version`` of each entry in ``plugins`` is the
  version of longpole that ships the plugin, so it becomes ``<version>``
  like ``tool_version``. Other ``version`` keys are format versions and stay.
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
    "cmake_version": "<version>",
    "tool_version": "<version>",
    "longpole": "<version>",
    "peak_parallelism": "<parallelism>",
    "average_parallelism": "<parallelism>",
}
MASKED_SUFFIXES = {"_ms": "<ms>", "_us": "<us>", "_kib": "<kib>"}
MASKED_WITH_NULL = {"metrics": "<metrics>"}
STORE_NAME = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.\d+(_[0-9a-f]{6})?")
FILE_API_HASH = re.compile(r"::@[0-9a-f]+")
TARGET_EDGE = re.compile(r"\btarget_edge:\d+")
NUMBER = re.compile(r"\d+(\.\d+)?")
SORTED_SIZE_LISTS = ("by_target", "largest")


def normalize_text(text: str, paths: Mapping[Path, str]) -> str:
    """``text`` with its paths placed and its File API hashes masked; the rest stays."""
    spellings = _spellings(paths)
    return _place_text(text, _path_pattern(spellings), spellings)


def normalize(document: object, paths: Mapping[Path, str]) -> str:
    """The stable text of a parsed report or trace; ``paths`` maps each path to its placeholder."""
    spellings = _spellings(paths)
    normal = _walk(document, None, _path_pattern(spellings), spellings)
    _sort_sizes(normal)
    _mask_plugin_versions(normal)
    return json.dumps(normal, sort_keys=True, indent=2) + "\n"


def _place_text(text: str, pattern: re.Pattern[str] | None, spellings: Mapping[str, str]) -> str:
    """Apply the path and File API hash rules to one string."""
    if pattern is not None:
        text = pattern.sub(lambda match: spellings[match.group()], text)
    return FILE_API_HASH.sub("::@<hash>", text)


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
    # A path starts where no name goes on before it, or right after an option
    # such as -I at the start of an argument: the option follows nothing, or a
    # character that ends an argument. It ends where a name cannot go
    # on; a dot ends it too unless a name follows.
    start = r"(?:(?<![\w.-])|(?<=-[A-Za-z])(?<![^\s\",;]-[A-Za-z]))"
    return re.compile(rf"{start}(?:{alternatives})(?![\w-]|\.\w)")


def _walk(
    value: object, key: str | None, pattern: re.Pattern[str] | None, spellings: Mapping[str, str]
) -> object:
    if key in MASKED_WITH_NULL:
        return MASKED_WITH_NULL[key]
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
        text = STORE_NAME.sub("<when>", _place_text(value, pattern, spellings))
        text = TARGET_EDGE.sub("target_edge:<n>", text)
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


def _mask_plugin_versions(document: object) -> None:
    """Mask ``plugins[].version`` in place, if the document has plugins."""
    plugins = _child(document, "plugins")
    if not isinstance(plugins, list):
        return
    for plugin in cast(list[object], plugins):
        if isinstance(plugin, dict) and "version" in plugin:
            cast(dict[str, object], plugin)["version"] = "<version>"


def _child(value: object, key: str) -> object:
    return cast(dict[str, object], value).get(key) if isinstance(value, dict) else None


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True)
