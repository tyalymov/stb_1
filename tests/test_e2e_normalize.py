from __future__ import annotations

from pathlib import Path

from tests.e2e.normalize import normalize_text


def test_paths_and_file_api_hashes_are_masked_once() -> None:
    source, build = Path("/tmp/run/source"), Path("/tmp/run/build")
    text = "source,/tmp/run/source\nbuild,/tmp/run/build\nlink:a::@6890427a\n"
    masked = normalize_text(text, source, build)
    assert masked == "source,<src>\nbuild,<build>\nlink:a::@<hash>\n"
    assert normalize_text(masked, source, build) == masked
