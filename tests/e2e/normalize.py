"""Turn the answers of one combination into text that is the same on every run of it.

The e2e test compares this text with the expected file. The queries on
``report.db`` select no times, sizes or versions, so only two rules remain,
and everything else stays, including the order of rows:

    build,compile:app::@6890427a1f51a3e7e1df:source:a.c,/tmp/x/src/a.c
    build,compile:app::@<hash>:source:a.c,<src>/a.c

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
- File API hashes. ``::@6890427a1f51a3e7e1df`` in action ids becomes
  ``::@<hash>``; the rest of the id stays.

Normalizing the text again gives the same text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

FILE_API_HASH = re.compile(r"::@[0-9a-f]+")


def normalize_text(text: str, paths: Mapping[Path, str]) -> str:
    """``text`` with its paths placed and its File API hashes masked; the rest stays."""
    spellings = _spellings(paths)
    pattern = _path_pattern(spellings)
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
