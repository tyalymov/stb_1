from __future__ import annotations

import re
from pathlib import Path

FILE_API_HASH = re.compile(r"::@[0-9a-f]+")


def normalize_text(text: str, source_dir: Path, build_dir: Path) -> str:
    text = text.replace(str(source_dir), "<src>").replace(str(build_dir), "<build>")
    return FILE_API_HASH.sub("::@<hash>", text)
