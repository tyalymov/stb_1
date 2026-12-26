"""The e2e normalizer: what it masks, what it keeps, and that it is stable."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.normalize import normalize, normalize_text

TMP = Path("/tmp/run")
PATHS = {TMP: "<tmp>", TMP / "src": "<src>", TMP / "build": "<build>", Path("/usr/bin/cc"): "<cc>"}


def _normal(document: object) -> Any:  # parsed JSON, which the tests index into
    return json.loads(normalize(document, PATHS))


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
    assert _normal({"argv": [text]}) == {"argv": [expected]}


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
    document = {"a": "/var/x/build/f", "b": "/private/var/x/build/f"}
    normal = json.loads(normalize(document, {Path("/private/var/x/build"): "<build>"}))
    assert normal == {"a": "<build>/f", "b": "<build>/f"}


def test_run_specific_values_are_masked_by_key_and_nulls_stay() -> None:
    """Times, sizes, machine and versions are masked; a null still shows it was absent.

    ``metrics`` is the exception: null or not, it is masked, because only
    the CMake version decides whether it is null.
    """
    document = {
        "lower_bound_ms": 1347,
        "waited_ms": None,
        "started_at": "2026-12-24T18:34:49.843000+00:00",
        "outputs": [{"path": {"root": "build", "path": "a.o"}, "size": 504}],
        "size_bytes": 1,
        "total_bytes": 2,
        "cpu_count": 16,
        "utilization": {"peak_parallelism": 2, "average_parallelism": 1.0004},
        "metrics": {"max_rss_kib": 5},
        "other": {"metrics": None},
        "tree": {"cmake_version": "4.4.5", "generator": "Ninja"},
        "tool_version": "0.0.1",
        "otherData": {"longpole": "0.0.1"},
        "event": {"ts": 506000, "dur": 620000, "pid": 10, "tid": 1},
        "args": {"output_sizes": [26], "max_rss_kib": 9392, "user_time_us": 45},
    }
    assert _normal(document) == {
        "lower_bound_ms": "<ms>",
        "waited_ms": None,
        "started_at": "<time>",
        "outputs": [{"path": {"root": "build", "path": "a.o"}, "size": "<bytes>"}],
        "size_bytes": "<bytes>",
        "total_bytes": "<bytes>",
        "cpu_count": "<cpus>",
        "utilization": {
            "peak_parallelism": "<parallelism>",
            "average_parallelism": "<parallelism>",
        },
        "metrics": "<metrics>",
        "other": {"metrics": "<metrics>"},
        "tree": {"cmake_version": "<version>", "generator": "Ninja"},
        "tool_version": "<version>",
        "otherData": {"longpole": "<version>"},
        "event": {"ts": "<us>", "dur": "<us>", "pid": 10, "tid": 1},
        "args": {"output_sizes": "<bytes>", "max_rss_kib": "<kib>", "user_time_us": "<us>"},
    }


def test_store_names_and_file_api_hashes_are_masked_and_the_rest_of_an_id_stays() -> None:
    """Members of the critical path keep their kind, target and source."""
    document = {
        "operation": "2026-12-24_18-34-50.0186_8b20b2/build/2026-12-24_18-34-50.332",
        "action": "compile:a::@6890427a1f51a3e7e1df:build:gen_a.c",
    }
    assert _normal(document) == {
        "operation": "<when>/build/<when>",
        "action": "compile:a::@<hash>:build:gen_a.c",
    }


def test_target_edge_numbers_are_masked_and_other_facts_keep_theirs() -> None:
    """CMake does not keep the order of the edges a target_edge number counts."""
    document = {"facts": ["target_edge:10", "target_edge:6", "command:build:7"]}
    assert _normal(document) == {"facts": ["target_edge:<n>", "target_edge:<n>", "command:build:7"]}


def test_only_the_recommendation_loses_its_numbers() -> None:
    """A wait reason keeps its line number; the recommendation depends on the machine."""
    document = {
        "reason": "b links a (CMakeLists.txt:40 target_link_libraries)",
        "recommendation": "At most 1 of 16 cores were busy at once (1.0 on average).",
    }
    assert _normal(document) == {
        "reason": "b links a (CMakeLists.txt:40 target_link_libraries)",
        "recommendation": "At most <n> of <n> cores were busy at once (<n> on average).",
    }


def test_plugin_versions_are_masked_and_format_versions_stay() -> None:
    """A plugin's version is longpole's; a section's version is its format."""
    document = {
        "plugins": [{"id": "clang", "status": "ok", "version": "0.0.1.dev0"}],
        "sections": {"core.tests": {"data": {"count": 0}, "version": 1}},
    }
    assert _normal(document) == {
        "plugins": [{"id": "clang", "status": "ok", "version": "<version>"}],
        "sections": {"core.tests": {"data": {"count": 0}, "version": 1}},
    }


def test_size_lists_are_sorted_after_masking_and_other_lists_keep_their_order() -> None:
    """Byte-size order depends on the compiler; the order of the critical path does not."""
    document = {
        "sections": {
            "core.sizes": {
                "data": {
                    "by_target": [{"target": "c", "total_bytes": 9}, {"target": "a"}],
                    "largest": [{"target": "b", "size_bytes": 2}, {"target": "a", "size_bytes": 1}],
                    "by_kind": [{"kind": "library"}, {"kind": "executable"}],
                }
            },
            "core.critical_path": {"data": {"links": [{"target": "c"}, {"target": "a"}]}},
        }
    }
    sections = _normal(document)["sections"]
    sizes = sections["core.sizes"]["data"]
    assert [row["target"] for row in sizes["by_target"]] == ["a", "c"]
    assert [row["target"] for row in sizes["largest"]] == ["a", "b"]
    assert [row["kind"] for row in sizes["by_kind"]] == ["library", "executable"]
    assert sections["core.critical_path"]["data"]["links"] == [{"target": "c"}, {"target": "a"}]


def test_the_text_is_sorted_pretty_json_and_normalizing_it_again_changes_nothing() -> None:
    """The expected files are this text, so a second pass must be a no-op."""
    document = {
        "z": 1,
        "a": ["/tmp/run/src/x.c", "2026-12-24_18-34-50.332", "link:a::@abc123"],
        "duration_ms": 5,
        "recommendation": "2 of 4",
    }
    text = normalize(document, PATHS)
    # Byte for byte: the expected files are this text and are reviewed as diffs.
    assert text.startswith('{\n  "a": [\n    "<src>/x.c",')
    assert text.endswith("}\n")
    assert normalize(json.loads(text), PATHS) == text
