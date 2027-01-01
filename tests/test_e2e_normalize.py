"""The e2e normalizer: what it masks, what it keeps, and that it is stable."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.normalize import normalize_text

TMP = Path("/tmp/run")
PATHS = {TMP: "<tmp>", TMP / "src": "<src>", TMP / "build": "<build>", Path("/usr/bin/cc"): "<cc>"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("/tmp/run/build/gen_a.c", "<build>/gen_a.c", id="nested-wins"),
        pytest.param("-DOUT=/tmp/run/build/x.c", "-DOUT=<build>/x.c", id="inside-an-argument"),
        pytest.param("-Wl,-rpath,/tmp/run/build", "-Wl,-rpath,<build>", id="after-a-comma"),
        pytest.param("/tmp/run/build2/x", "<tmp>/build2/x", id="no-partial-name"),
        pytest.param("nothing in /tmp/run/build.", "nothing in <build>.", id="sentence-end"),
        pytest.param("/usr/bin/cc1", "/usr/bin/cc1", id="longer-tool-name"),
        pytest.param("/tmp/running", "/tmp/running", id="other-directory"),
    ],
)
def test_paths_become_placeholders_at_path_boundaries(text: str, expected: str) -> None:
    """Longest path first, never part of a longer name."""
    assert normalize_text(text, PATHS) == expected


def test_text_masks_file_api_hashes_and_keeps_the_rest() -> None:
    """The queries select no times, sizes or versions, so nothing else is masked."""
    line = "build,compile:a::@6890427a:source:a.c,/tmp/run/src/a.c,0,2026-12-24_18-34-50.3\n"
    assert normalize_text(line, PATHS) == (
        "build,compile:a::@<hash>:source:a.c,<src>/a.c,0,2026-12-24_18-34-50.3\n"
    )


def test_normalizing_the_text_again_changes_nothing() -> None:
    """The expected files are this text, so a second pass must be a no-op."""
    text = normalize_text("-- files\nsource,/tmp/run/src/x.c,link:a::@abc123\n", PATHS)
    assert text == "-- files\nsource,<src>/x.c,link:a::@<hash>\n"
    assert normalize_text(text, PATHS) == text
