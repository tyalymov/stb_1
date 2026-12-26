"""The schema doc shows the critical path query the e2e tests run.

``docs/schema.md`` prints ``tests/e2e/queries/critical_path.sql`` as an example
and says that it is that file. The doc leaves out the comment lines at the top
of the file, which its own text replaces.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCHEMA_DOC = ROOT / "docs" / "schema.md"
CRITICAL_PATH = ROOT / "tests" / "e2e" / "queries" / "critical_path.sql"


def _doc_block() -> str:
    """The one SQL block under "The critical path"; the heading anchors the search."""
    text = SCHEMA_DOC.read_text(encoding="utf-8")
    _, found, after = text.partition("### The critical path\n")
    assert found, "docs/schema.md has no section 'The critical path'"
    section = re.split(r"^#{1,3} ", after, maxsplit=1, flags=re.MULTILINE)[0]
    blocks = re.findall(r"^```sql\n(.*?)^```", section, flags=re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1, f"expected one sql block, found {len(blocks)}"
    return blocks[0]


def _query_without_leading_comments() -> str:
    """The e2e query with the comment lines at its top left out."""
    lines = CRITICAL_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
    first = next(i for i, line in enumerate(lines) if not line.startswith("--"))
    return "".join(lines[first:])


def test_the_critical_path_block_is_the_e2e_query() -> None:
    """The SQL block of the doc is the e2e query below its comment lines."""
    assert _doc_block() == _query_without_leading_comments()
