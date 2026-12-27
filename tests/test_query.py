"""``longpole query``: the three formats, and the refusals that leave the report as it was."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from longpole import database
from longpole.cli import main
from tests.support.text import normalize

WARNINGS = "SELECT id, source, session_id, text FROM warnings ORDER BY id"


@pytest.fixture
def report(tmp_path: Path) -> Path:
    """A report with two warnings, one of them with a comma and quotes in its text."""
    path = tmp_path / "report.db"
    conn = database.create(path, build="b", key="k")
    conn.executemany(
        "INSERT INTO warnings (source, text) VALUES (?, ?)",
        [("graph", "no writer for out/gen.h"), ("store", 'tree "b", no fileapi')],
    )
    conn.close()
    return path


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    """Run longpole and return its exit code, stdout and stderr."""
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_table_aligns_columns_under_a_header(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each column is as wide as its widest value; NULL is an empty cell; nothing is cut."""
    code, out, _ = run(capsys, "query", str(report), WARNINGS)
    assert code == 0
    assert out == (
        "id  source  session_id  text\n"
        "1   graph               no writer for out/gen.h\n"
        '2   store               tree "b", no fileapi\n'
    )


def test_a_statement_that_starts_with_a_comment_runs(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    statement = "-- note\nSELECT 1 AS one"
    assert run(capsys, "query", str(report), statement)[:2] == (0, "one\n1\n")


def test_the_table_keeps_a_value_wider_than_the_terminal(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pipe gets the whole value on one line."""
    wide = "x" * 300
    code, out, _ = run(capsys, "query", str(report), f"SELECT '{wide}' AS path")
    assert code == 0
    assert out == f"path\n{wide}\n"


def test_the_table_ends_a_row_at_its_last_value(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Empty trailing cells leave no padding; a space inside a value stays."""
    statement = (
        "SELECT 'ab' AS a, 'c' AS b, NULL AS c "
        "UNION ALL SELECT NULL, NULL, NULL "
        "UNION ALL SELECT 'x', ' ', ''"
    )
    code, out, _ = run(capsys, "query", str(report), statement)
    assert code == 0
    assert out == "a   b  c\nab  c\n\nx    \n"


def test_json_is_a_list_of_objects_by_column_name(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Numbers stay numbers and NULL is null."""
    code, out, _ = run(capsys, "query", str(report), WARNINGS, "--output-format", "json")
    assert code == 0
    assert json.loads(out) == [
        {"id": 1, "source": "graph", "session_id": None, "text": "no writer for out/gen.h"},
        {"id": 2, "source": "store", "session_id": None, "text": 'tree "b", no fileapi'},
    ]


def test_json_refuses_duplicate_column_names_until_they_are_aliased(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second ``id`` would silently replace the first in an object."""
    args = ("--output-format", "json")
    code, out, err = run(capsys, "query", str(report), "SELECT 1 AS id, 2 AS id", *args)
    assert code == 1
    assert out == ""
    assert "distinct aliases" in normalize(err)
    code, out, _ = run(capsys, "query", str(report), "SELECT 1 AS id, 2 AS other", *args)
    assert code == 0
    assert json.loads(out) == [{"id": 1, "other": 2}]


def test_csv_quotes_what_needs_it(report: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A header line, then one line per row, each ended by a bare newline."""
    code, out, _ = run(capsys, "query", str(report), WARNINGS, "--output-format", "csv")
    assert code == 0
    assert out == (
        "id,source,session_id,text\n"
        "1,graph,,no writer for out/gen.h\n"
        '2,store,,"tree ""b"", no fileapi"\n'
    )


@pytest.mark.parametrize("number", ["1e999", "-1e999"])
def test_json_refuses_an_infinite_number(
    report: Path, capsys: pytest.CaptureFixture[str], number: str
) -> None:
    sql = f"SELECT {number} AS value"
    code, out, err = run(capsys, "query", str(report), sql, "--output-format", "json")
    assert code == 1
    assert out == ""
    assert "cannot hold an infinite number" in normalize(err)


def test_csv_keeps_line_breaks_inside_a_value(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sql = "SELECT 'a' || char(13) || 'b' AS cr, 'c' || char(10) || 'd' AS lf, 'e\r\nf' AS crlf"
    code, out, _ = run(capsys, "query", str(report), sql, "--output-format", "csv")
    assert code == 0
    assert list(csv.reader(io.StringIO(out, newline=""))) == [
        ["cr", "lf", "crlf"],
        ["a\rb", "c\nd", "e\r\nf"],
    ]


@pytest.mark.parametrize(
    ("output_format", "expected"),
    [("table", "id  text\n"), ("csv", "id,text\n"), ("json", "[]\n")],
)
def test_no_rows_print_the_header_alone(
    report: Path, capsys: pytest.CaptureFixture[str], output_format: str, expected: str
) -> None:
    """A query that matches nothing still says which columns it has, where the format can."""
    sql = "SELECT id, text FROM warnings WHERE source = 'plugin'"
    code, out, _ = run(capsys, "query", str(report), sql, "--output-format", output_format)
    assert code == 0
    assert out == expected


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT NULL AS value", "value\n\n"),
        ("SELECT 'a' AS value UNION ALL SELECT NULL", "value\na\n\n"),
        ("SELECT 'abc  ' AS value", "value\nabc  \n"),
    ],
)
def test_the_table_keeps_empty_rows_and_trailing_spaces(
    report: Path, capsys: pytest.CaptureFixture[str], sql: str, expected: str
) -> None:
    """The last column is written as it is, and every row ends in a newline."""
    code, out, _ = run(capsys, "query", str(report), sql)
    assert code == 0
    assert out == expected


@pytest.mark.parametrize("output_format", ["table", "csv"])
def test_a_blob_is_lowercase_hex(
    report: Path, capsys: pytest.CaptureFixture[str], output_format: str
) -> None:
    """Text cannot hold bytes, so a blob is written as hex."""
    sql = "SELECT x'00FF10' AS digest"
    code, out, _ = run(capsys, "query", str(report), sql, "--output-format", output_format)
    assert code == 0
    assert out == "digest\n00ff10\n"


def test_a_blob_in_json_is_the_same_hex(report: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """JSON has no bytes either, so it gets the hex the table shows."""
    sql = "SELECT x'00FF10' AS digest"
    code, out, _ = run(capsys, "query", str(report), sql, "--output-format", "json")
    assert code == 0
    assert json.loads(out) == [{"digest": "00ff10"}]


def test_a_write_is_refused_and_changes_nothing(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One readable line, exit 1, and both warnings are still there."""
    code, out, err = run(capsys, "query", str(report), "DELETE FROM warnings")
    assert code == 1
    assert out == ""
    assert "ERROR: a query may only read" in normalize(err)
    with closing(sqlite3.connect(report)) as conn:
        assert conn.execute("SELECT count(*) FROM warnings").fetchone() == (2,)


def test_two_statements_are_refused(report: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Only one statement runs, so a harmless first one cannot carry a second."""
    code, out, err = run(capsys, "query", str(report), "SELECT 1; DELETE FROM warnings")
    assert code == 1
    assert out == ""
    assert "one statement at a time" in normalize(err)


@pytest.mark.parametrize("sql", ["", "-- comment"])
def test_sql_without_a_statement_is_refused(
    report: Path, capsys: pytest.CaptureFixture[str], sql: str
) -> None:
    code, out, err = run(capsys, "query", str(report), sql)
    assert code == 1
    assert out == ""
    assert "query returned no columns" in normalize(err)


def test_bad_sql_is_refused(report: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """SQLite's own message names what is wrong."""
    code, _, err = run(capsys, "query", str(report), "SELECT nope FROM warnings")
    assert code == 1
    assert "ERROR: no such column: nope" in normalize(err)


def test_a_missing_report_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Opening read-only creates no file where none was."""
    missing = tmp_path / "report.db"
    code, _, err = run(capsys, "query", str(missing), "SELECT 1")
    assert code == 1
    assert f"ERROR: {missing} does not exist" in normalize(err)
    assert not missing.exists()


def test_a_file_that_is_no_report_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Text is not a SQLite file, and a SQLite file without ``meta`` is not a report."""
    text = tmp_path / "notes.db"
    text.write_text("not a database, just text that is long enough to fill a header\n" * 2)
    other = tmp_path / "other.db"
    with closing(sqlite3.connect(other, isolation_level=None)) as conn:
        conn.execute("CREATE TABLE t (x)")
    for path in (text, other):
        code, _, err = run(capsys, "query", str(path), "SELECT 1")
        assert code == 1
        assert "is not a longpole report" in normalize(err)


def test_another_schema_version_is_refused(
    report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report of a schema this longpole does not read."""
    with closing(sqlite3.connect(report, isolation_level=None)) as conn:
        conn.execute("UPDATE meta SET schema_version = 2")
    code, _, err = run(capsys, "query", str(report), "SELECT 1")
    assert code == 1
    assert "has schema version 2; this longpole reads version 1" in normalize(err)
