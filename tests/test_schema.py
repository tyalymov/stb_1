"""Instrumentation files pass the vendored CMake schemas, and bad ones are named precisely."""

from __future__ import annotations

import pytest

from longpole.jsonfields import Json
from tests.conftest import BuiltChain
from tests.support.cmake import InstrumentationQuery
from tests.support.schemas import cmake_violation
from tests.support.text import normalize


def _snippet(**overrides: object) -> Json:
    """A minimal valid data-1.0 compile snippet, with fields overridden on request."""
    snippet: Json = {
        "version": {"major": 1, "minor": 0},
        "role": "compile",
        "command": "cc -c a.c",
        "workingDir": "/build",
        "result": 0,
        "timeStart": 1700000000000,
        "duration": 12,
        "target": "a",
        "language": "C",
        "source": "/src/a.c",
        "outputs": ["a.o"],
        "outputSizes": [100],
        "config": "",
    }
    snippet.update(overrides)
    return snippet


def test_minimal_snippet_is_valid() -> None:
    """The smallest compile snippet the schema allows passes."""
    assert cmake_violation("snippet", _snippet()) is None


def test_missing_required_field_is_reported_with_its_name() -> None:
    """A snippet without ``duration`` fails, and the message says which field is missing."""
    snippet = _snippet()
    del snippet["duration"]
    violation = normalize(cmake_violation("snippet", snippet) or "")
    assert "'duration' is a required property" in violation


def test_error_message_points_into_the_document() -> None:
    """A bad nested value is located by its JSON path."""
    violation = cmake_violation("snippet", _snippet(version={"major": 1, "minor": "two"}))
    assert normalize(violation or "").startswith("at version/minor:")


def test_index_minor_version_outside_v1_is_rejected() -> None:
    """The index schema only knows minors 0 to 2."""
    index: Json = {
        "version": {"major": 1, "minor": 3},
        "buildDir": "/build",
        "dataDir": "/build/.cmake/instrumentation/v1/data",
        "hook": "postCMakeBuild",
        "snippets": [],
    }
    assert cmake_violation("index", index) is not None


def test_query_we_write_is_valid() -> None:
    """The query layout the test support (and later ``enable``) writes passes the query schema."""
    query = InstrumentationQuery(
        hooks=("postCMakeBuild",), callbacks=("longpole capture",), options=("processMetrics",)
    )
    assert cmake_violation("query", query.to_json()) is None


@pytest.mark.cmake
@pytest.mark.slow
def test_everything_cmake_writes_passes_its_own_schema(built_chain: BuiltChain) -> None:
    """Indexes and snippets from every installed CMake conform to the vendored schemas."""
    for capture in built_chain.captures:
        assert cmake_violation("index", capture.index) is None, capture.directory
        for position, snippet in enumerate(capture.snippets):
            assert cmake_violation("snippet", snippet) is None, (capture.directory, position)
