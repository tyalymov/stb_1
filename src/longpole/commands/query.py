from __future__ import annotations

from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import database, output
from longpole.output import RowsFormat


def query(
    report: Path,
    sql: Annotated[str, Parameter(allow_leading_hyphen=True)],
    /,
    *,
    output_format: RowsFormat = "table",
) -> int:
    """Run one SQL statement that only reads on a report, and print its rows.

    A table or CSV starts with a header row, also when no row matches, and
    NULL is an empty cell there. JSON keeps null, and no rows give an empty
    list. Values are never cut or wrapped; a blob is lowercase hex.

    Args:
        report: Report file to read.
        sql: One statement, such as SELECT or WITH; a write or a second statement is refused.
        output_format: table (the default) for a terminal, json for a list of objects
            keyed by column name, csv for a spreadsheet.
    """
    conn = database.open_read_only(report)
    try:
        found = database.read(conn, sql)
    finally:
        conn.close()
    output.rows(found, output_format)
    return 0
