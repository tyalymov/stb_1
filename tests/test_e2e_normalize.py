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
        pytest.param("/private/tmp/run/src", "<src>", id="private-spelling"),
        pytest.param("-DOUT=/tmp/run/build/x.c", "-DOUT=<build>/x.c", id="inside-an-argument"),
        pytest.param("-Wl,-rpath,/tmp/run/build", "-Wl,-rpath,<build>", id="after-a-comma"),
        pytest.param("-I/tmp/run/build", "-I<build>", id="after-an-option"),
        pytest.param("x-I/tmp/run/build", "x-I/tmp/run/build", id="option-inside-a-word"),
        pytest.param("/tmp/run/build2/x", "<tmp>/build2/x", id="no-partial-name"),
        pytest.param("nothing in /tmp/run/build.", "nothing in <build>.", id="sentence-end"),
        pytest.param("/usr/bin/cc1", "/usr/bin/cc1", id="longer-tool-name"),
        pytest.param("/tmp/running", "/tmp/running", id="other-directory"),
    ],
)
def test_paths_become_placeholders_at_path_boundaries(text: str, expected: str) -> None:
    """Longest path first, either macOS spelling, never part of a longer name."""
    assert normalize_text(text, PATHS) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("cc -I/tmp/run/build -c", "cc -I<build> -c", id="after-a-space"),
        pytest.param('"cc -I/tmp/run/build"', '"cc -I<build>"', id="after-a-quote"),
        pytest.param("a,-I/tmp/run/src", "a,-I<src>", id="after-a-comma"),
        pytest.param("x;-I/tmp/run/src", "x;-I<src>", id="after-a-semicolon"),
        pytest.param("cc x-I/tmp/run/build", "cc x-I/tmp/run/build", id="inside-a-word"),
    ],
)
def test_text_places_paths_after_an_option_anywhere_in_a_line(text: str, expected: str) -> None:
    """A query joins the words of a command line, so an option is not always at the start."""
    assert normalize_text(text, PATHS) == expected


def test_text_masks_file_api_hashes_and_keeps_the_rest() -> None:
    """The queries select no times, sizes or versions, so nothing else is masked."""
    line = "build,compile:a::@6890427a:source:a.c,/tmp/run/src/a.c,0,2026-12-24_18-34-50.3\n"
    assert normalize_text(line, PATHS) == (
        "build,compile:a::@<hash>:source:a.c,<src>/a.c,0,2026-12-24_18-34-50.3\n"
    )


def test_a_private_path_also_matches_without_the_prefix() -> None:
    """On macOS the tmp_path of pytest starts with /private; CMake's argv often does not."""
    text = "/var/x/build/f,/private/var/x/build/f"
    assert normalize_text(text, {Path("/private/var/x/build"): "<build>"}) == "<build>/f,<build>/f"


def test_normalizing_the_text_again_changes_nothing() -> None:
    """The expected files are this text, so a second pass must be a no-op."""
    text = normalize_text("-- files\nsource,/tmp/run/src/x.c,link:a::@abc123\n", PATHS)
    assert text == "-- files\nsource,<src>/x.c,link:a::@<hash>\n"
    assert normalize_text(text, PATHS) == text
